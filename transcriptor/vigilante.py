"""Vigila la carpeta de entrada y procesa cada audio nuevo, uno a la vez."""
from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .config import CARPETAS_SIN_GRABACIONES, EXTENSIONES_AUDIO
from .avisos import Alertas, explicar
from .estado import Estado
from .gmail import Gmail
from .mensajes import Mensajes
from .grabadora import Importador, vigilar_conexiones
from .proceso import Procesador
from .respaldo import Respaldo

log = logging.getLogger("transcriptor")

REINTENTO = 30 * 60  # segundos antes de reintentar un audio que falló
CAUSAS = ("claude", "conexion")  # problemas comunes a todas las grabaciones (una sola alerta)
DISCO_MINIMO = 5 * 1024**3  # bytes libres por debajo de los cuales se avisa


def revisar_disco(config: dict, alertas: Alertas) -> None:
    import shutil

    try:
        libre = shutil.disk_usage(Path(config["carpeta_salida"])).free
    except OSError:
        return
    if libre < DISCO_MINIMO:
        alertas.alertar("disco", "⚠️ Queda poco espacio en el PC",
                        f"Solo quedan {libre / 1024**3:.1f} GB libres. Libera espacio para que sigan entrando grabaciones.")
    else:
        alertas.resolver("disco", "✅ Ya hay espacio en el PC")


def es_audio(ruta: Path, base: Path | None = None) -> bool:
    """Audio a procesar: ni archivos ni carpetas ocultas (".trash" de la app del celular, ".stfolder" de Syncthing)."""
    if ruta.suffix.lower() not in EXTENSIONES_AUDIO:
        return False
    try:
        partes = ruta.relative_to(base).parts if base else (ruta.name,)
    except ValueError:
        partes = (ruta.name,)
    return not any(p.startswith(".") or p.lower() in CARPETAS_SIN_GRABACIONES for p in partes)


def esperar_estable(ruta: Path, segundos: float, intervalo: float = 1.0) -> bool:
    """Espera a que el archivo deje de crecer (copia desde la grabadora o sincronización)."""
    ultimo, estable_desde = -1, time.time()
    while True:
        try:
            tam = ruta.stat().st_size
        except FileNotFoundError:
            return False
        if tam != ultimo:
            ultimo, estable_desde = tam, time.time()
        elif time.time() - estable_desde >= segundos and tam > 0:
            return True
        time.sleep(intervalo)


def bloquear_instancia(ruta: Path):
    """Candado para que solo corra un "vigilar" a la vez. Devuelve el archivo abierto, o None si ya hay otro."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    archivo = open(ruta, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt

            archivo.seek(0)
            msvcrt.locking(archivo.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        archivo.close()
        return None
    return archivo  # el candado se suelta al cerrar el archivo o al terminar el proceso


def vigilar(procesador: Procesador, config: dict, detener: threading.Event | None = None) -> bool:
    """Procesa lo que llegue a la carpeta de entrada hasta Ctrl+C (o hasta `detener`). False si ya había otro."""
    candado = bloquear_instancia(Path(config["carpeta_salida"]) / ".vigilar.lock")
    if candado is None:
        log.error("Ya hay otro \"vigilar\" corriendo (quizá la tarea de Windows). No se inicia otro.")
        return False
    entrada: Path = config["carpeta_entrada"]
    entrada.mkdir(parents=True, exist_ok=True)
    cola: queue.Queue[Path] = queue.Queue()
    pendientes: set[Path] = set()  # en la cola o procesándose
    fallidos: dict[Path, float] = {}  # para no reintentar cada minuto lo que falla
    candado_cola = threading.Lock()
    bov = procesador.boveda()
    estado = Estado(bov.raiz if bov else None)
    procesador.al_etapa = estado.etapa

    def encolar(ruta: Path) -> None:
        with candado_cola:
            if ruta not in pendientes:
                pendientes.add(ruta)
                cola.put(ruta)

    def revisar() -> None:
        """Encola lo que haya en la carpeta sin procesar: al empezar y cada cierto tiempo, por si
        el observador de archivos se pierde algún aviso (pasa con Syncthing y en segundo plano)."""
        ahora = time.time()
        try:
            for ruta in sorted(entrada.rglob("*")):
                if (ruta.is_file() and es_audio(ruta, entrada) and ahora - fallidos.get(ruta, 0) > REINTENTO
                        and not procesador.ya_procesado(ruta)):
                    encolar(ruta)
        except OSError:
            log.exception("No se pudo revisar %s", entrada)

    class _Avisos(FileSystemEventHandler):
        def on_created(self, evento):
            if not evento.is_directory:
                encolar(Path(evento.src_path))

        def on_moved(self, evento):
            if not evento.is_directory:
                encolar(Path(evento.dest_path))

    def nuevo_observador() -> Observer:
        obs = Observer()
        obs.schedule(_Avisos(), str(entrada), recursive=True)
        obs.start()
        return obs

    revisar()
    observador = nuevo_observador()
    log.info("Vigilando %s  (Ctrl+C para salir)", entrada)

    def trabajador():
        while True:
            ruta = cola.get()
            try:
                if not es_audio(ruta, entrada):
                    continue
                if not esperar_estable(ruta, config["espera_archivo_estable"]):
                    continue
                if procesador.ya_procesado(ruta):
                    continue
                estado.empezar(ruta.name, len(pendientes) - 1)
                procesador.procesar(ruta)
                estado.terminar(len(pendientes) - 1, procesador.ultima_nota, bov.raiz if bov else None)
                fallidos.pop(ruta, None)
                alertas.resolver(f"procesar:{ruta.name}", "✅ Ya se procesó", ruta.name)
                for causa in CAUSAS:
                    alertas.resolver(f"causa:{causa}", "✅ Los resúmenes volvieron a funcionar")
            except Exception as e:
                fallidos[ruta] = time.time()
                log.exception("Error procesando %s (se reintentará en %d min)", ruta, REINTENTO // 60)
                causa, texto = explicar(e)
                estado.terminar(len(pendientes) - 1, error=texto or str(e)[:200])
                if causa:
                    alertas.alertar(f"causa:{causa}", "⚠️ Las grabaciones no se están resumiendo", texto)
                else:
                    alertas.alertar(f"procesar:{ruta.name}", "⚠️ No se pudo procesar una grabación",
                                    f"{ruta.name}: {texto}. Se reintenta cada {REINTENTO // 60} min.")
            finally:
                with candado_cola:
                    pendientes.discard(ruta)
                estado.cola(len(pendientes))
                cola.task_done()

    threading.Thread(target=trabajador, daemon=True).start()

    detener = detener or threading.Event()
    cfg_g = config["grabadora"]
    if cfg_g["activo"]:
        # Lo que copie aparece en la carpeta de entrada y lo toma el observador de arriba
        importador = Importador(config, ya_procesado=procesador.ya_procesado)
        threading.Thread(
            target=vigilar_conexiones, args=(importador, cfg_g["intervalo"], detener), daemon=True
        ).start()
        log.info("Esperando la grabadora (%s). Conéctala y sus audios nuevos se procesan solos.",
                 ", ".join(cfg_g["nombres"]))
    def indices() -> None:
        """Obsidian: voces, tareas hechas, preguntas, resumen semanal, fichas y recordatorios."""
        try:
            bov = procesador.boveda()
            if bov:
                procesador.nota_de_voces(aplicar=True)
                bov.actualizar_indices()
                procesador.buscar_en_grabaciones()
                procesador.responder_preguntas()
                procesador.resumen_semanal()
                procesador.fichas_personas()
                procesador.fichas_temas()
                procesador.recordar_pendientes()
        except Exception:
            log.exception("No se pudieron actualizar Pendientes y el diario de Obsidian")

    respaldo = Respaldo(config)
    alertas = Alertas(config)
    if respaldo.activo:
        log.info("Respaldo cifrado cada %s h en %s", config["respaldo"].get("cada_horas", 24),
                 config["respaldo"]["repositorio"])
    mensajes = Mensajes(config)
    hilo_voces: list[threading.Thread] = []

    def notas_de_voz() -> None:
        """Transcribe en otro hilo las notas de voz de los chats; las grabaciones van primero."""
        if not (mensajes.pendientes or mensajes.fotos_pendientes) or any(h.is_alive() for h in hilo_voces):
            return

        def trabajar():
            try:
                if mensajes.pendientes:
                    mensajes.transcribir_pendientes(procesador.motor, seguir=lambda: not pendientes)
                mensajes.describir_pendientes()  # fotos: con Claude, no ocupa el PC
                mensajes.revisar()  # para que el texto aparezca ya en las notas
            except Exception:
                log.exception("No se pudieron transcribir las notas de voz o describir las fotos de WhatsApp")

        hilo_voces[:] = [threading.Thread(target=trabajar, daemon=True, name="notas-de-voz")]
        hilo_voces[0].start()
    correo = Gmail(config)
    if correo.activo:
        log.info("Gmail: correos nuevos cada %s min en %s", config["gmail"].get("cada_minutos", 15), correo.carpeta)
    def latir() -> None:
        # En su propio hilo: las tareas de cada minuto (fichas, correos) pueden tardar
        while not detener.wait(30):
            estado.latido()

    threading.Thread(target=latir, daemon=True, name="estado").start()
    cada = config.get("revision_periodica", 60)
    ultima = time.time()
    indices()
    try:
        while not detener.wait(1):
            if not observador.is_alive():
                log.warning("El observador de archivos se detuvo; se reinicia.")
                observador = nuevo_observador()
            if time.time() - ultima >= cada:
                ultima = time.time()
                revisar()
                indices()
                procesador.archivar_antiguos()
                respaldo.en_segundo_plano()
                correo.en_segundo_plano(alertas)
                try:
                    mensajes.revisar()
                    notas_de_voz()
                except Exception:
                    log.exception("No se pudieron pasar los mensajes de WhatsApp y Teams a Obsidian")
                revisar_disco(config, alertas)
    except KeyboardInterrupt:
        log.info("Deteniendo...")
    finally:
        detener.set()
        observador.stop()
        observador.join()
        candado.close()
    return True
