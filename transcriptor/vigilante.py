"""Vigila la carpeta de entrada y procesa cada audio nuevo, uno a la vez."""
from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .config import EXTENSIONES_AUDIO
from .grabadora import Importador, vigilar_conexiones
from .proceso import Procesador

log = logging.getLogger("transcriptor")


def es_audio(ruta: Path, base: Path | None = None) -> bool:
    """Audio a procesar: ni archivos ni carpetas ocultas (".trash" de la app del celular, ".stfolder" de Syncthing)."""
    if ruta.suffix.lower() not in EXTENSIONES_AUDIO:
        return False
    try:
        partes = ruta.relative_to(base).parts if base else (ruta.name,)
    except ValueError:
        partes = (ruta.name,)
    return not any(p.startswith(".") for p in partes)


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


class _Manejador(FileSystemEventHandler):
    def __init__(self, cola: queue.Queue):
        self.cola = cola

    def on_created(self, evento):
        if not evento.is_directory:
            self.cola.put(Path(evento.src_path))

    def on_moved(self, evento):
        if not evento.is_directory:
            self.cola.put(Path(evento.dest_path))


def vigilar(procesador: Procesador, config: dict) -> None:
    entrada: Path = config["carpeta_entrada"]
    entrada.mkdir(parents=True, exist_ok=True)
    cola: queue.Queue[Path] = queue.Queue()

    # Lo que ya estaba en la carpeta y no se ha procesado
    for ruta in sorted(entrada.rglob("*")):
        if ruta.is_file() and es_audio(ruta, entrada) and not procesador.ya_procesado(ruta):
            cola.put(ruta)

    observador = Observer()
    observador.schedule(_Manejador(cola), str(entrada), recursive=True)
    observador.start()
    log.info("Vigilando %s  (Ctrl+C para salir)", entrada)

    en_cola: set[Path] = set()

    def trabajador():
        while True:
            ruta = cola.get()
            try:
                if ruta in en_cola or not es_audio(ruta, entrada):
                    continue
                en_cola.add(ruta)
                if not esperar_estable(ruta, config["espera_archivo_estable"]):
                    continue
                if procesador.ya_procesado(ruta):
                    continue
                procesador.procesar(ruta)
            except Exception:
                log.exception("Error procesando %s", ruta)
            finally:
                en_cola.discard(ruta)
                cola.task_done()

    threading.Thread(target=trabajador, daemon=True).start()

    detener = threading.Event()
    cfg_g = config["grabadora"]
    if cfg_g["activo"]:
        # Lo que copie aparece en la carpeta de entrada y lo toma el observador de arriba
        importador = Importador(config, ya_procesado=procesador.ya_procesado)
        threading.Thread(
            target=vigilar_conexiones, args=(importador, cfg_g["intervalo"], detener), daemon=True
        ).start()
        log.info("Esperando la grabadora (%s). Conéctala y sus audios nuevos se procesan solos.",
                 ", ".join(cfg_g["nombres"]))
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        log.info("Deteniendo...")
    finally:
        detener.set()
        observador.stop()
        observador.join()
