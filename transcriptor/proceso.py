"""Flujo principal: audio → transcripción → (quién habla) → resumen → archivos."""
from __future__ import annotations

import json
import logging
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from . import hablantes as hb
from . import obsidian
from . import resumir as mod_resumir
from . import salida
from .resumir import _mmss
from .transcribir import Transcripcion, crear_motor

log = logging.getLogger("transcriptor")
_CERROJO_MOTOR = threading.Lock()

# Grabadora Sony: "261206_1151.mp3" = 2026-12-06 11:51. Sirve cuando la copia no conserva la fecha
# del archivo (la app de Android copia con la fecha de hoy).
_NOMBRE_SONY = re.compile(r"^(\d{2})(\d{2})(\d{2})_(\d{2})(\d{2})(?!\d)")


def fecha_grabacion(ruta: Path) -> datetime:
    m = _NOMBRE_SONY.match(ruta.stem)
    if m:
        try:
            return datetime(2000 + int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]))
        except ValueError:
            pass
    return datetime.fromtimestamp(ruta.stat().st_mtime)


class Procesador:
    def __init__(self, config: dict, motor=None, cliente_claude=None, diarizador=None, cargar_audio=None):
        self.config = config
        self._motor = motor  # se crea al primer uso (cargar el modelo tarda)
        self._diarizador = diarizador
        self._cargar_audio = cargar_audio or hb.cargar_audio
        self.cliente_claude = cliente_claude
        self.salida = Path(config["carpeta_salida"])
        self.ruta_estado = self.salida / ".procesados.json"
        self.al_etapa = None  # "vigilar" lo usa para mostrar en el celular en qué va
        self.ultima_nota: Path | None = None

    @property
    def con_voces(self) -> bool:
        return bool(self.config["hablantes"]["activo"])

    @property
    def motor(self):
        with _CERROJO_MOTOR:  # las notas de voz se transcriben en otro hilo: un solo modelo en memoria
            return self._cargar_motor()

    def _cargar_motor(self):
        if self._motor is None:
            cfg = dict(self.config["transcripcion"], palabras=self.con_voces)
            log.info("Cargando modelo %s (%s)...", cfg["modelo"], cfg["motor"])
            self._motor = crear_motor(cfg)
        return self._motor

    @property
    def diarizador(self):
        if self._diarizador is None:
            self._diarizador = hb.Diarizador(self.config["hablantes"])
        return self._diarizador

    def biblioteca(self) -> hb.BibliotecaVoces:
        cfg = self.config["hablantes"]
        ruta = Path(cfg["biblioteca"]).expanduser() if cfg.get("biblioteca") else self.salida / ".voces.json"
        return hb.BibliotecaVoces(ruta, cfg["max_muestras_por_persona"])

    # --- estado: evita reprocesar el mismo archivo ---
    def _estado(self) -> dict:
        if self.ruta_estado.exists():
            return json.loads(self.ruta_estado.read_text(encoding="utf-8"))
        return {}

    def _guardar_estado(self, estado: dict) -> None:
        self.salida.mkdir(parents=True, exist_ok=True)
        self.ruta_estado.write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")

    @staticmethod
    def _clave(ruta: Path) -> str:
        st = ruta.stat()
        return f"{ruta.name}|{st.st_size}|{int(st.st_mtime)}"

    def ya_procesado(self, ruta: Path) -> bool:
        estado = self._estado()
        if self._clave(ruta) in estado:
            return True
        m = _NOMBRE_SONY.match(ruta.stem)
        if m:
            # La misma grabación pudo llegar por el celular y por el USB del PC, con otra fecha de archivo
            # o con otro nombre ("261206_1151 (1).mp3"): la marca de tiempo y el tamaño la identifican
            tam = str(ruta.stat().st_size)
            for clave in estado:
                nombre, _, resto = clave.partition("|")
                if nombre.startswith(m.group(0)) and resto.split("|")[0] == tam:
                    return True
        return False

    def carpeta_para(self, ruta: Path) -> Path:
        fecha = fecha_grabacion(ruta).strftime("%Y-%m-%d_%H%M")
        # Nombres del celular como "lunes, 1 h 09 min a. m..m4a": espacios raros y punto final,
        # que Windows quita en silencio de los nombres de carpeta
        nombre = re.sub(r"\s+", " ", ruta.stem).strip(" .") or "audio"
        return self.salida / f"{fecha}_{nombre}"

    # --- flujo ---
    def procesar(self, ruta: Path, con_resumen: bool | None = None) -> Path:
        ruta = Path(ruta)
        con_resumen = self.config["resumen"]["activo"] if con_resumen is None else con_resumen
        destino = self.carpeta_para(ruta)

        self.ultima_nota = None
        t = salida.cargar_transcripcion(destino)
        if t is None:
            self._etapa("Transcribiendo")
            log.info("Transcribiendo %s ...", ruta.name)
            inicio = time.time()
            t = self.motor.transcribir(ruta, al_avanzar=_barra)
            seg = time.time() - inicio
            print(file=sys.stderr)
            log.info("Transcrito: %.0f s de audio en %.0f s (x%.1f)", t.duracion, seg, t.duracion / max(seg, 1))
            salida.guardar_transcripcion(t, destino)
        else:
            log.info("Usando transcripción existente de %s", destino.name)

        if self.con_voces and hb.leer_info(destino) is None and t.segmentos:
            self._etapa("Separando voces")
            self._separar_voces(ruta, t, destino)

        if con_resumen:
            self._etapa("Resumiendo")
        nota = self._resumir(t, destino, ruta.name) if con_resumen else None
        self.ultima_nota = nota

        estado = self._estado()
        estado[self._clave(ruta)] = destino.name
        self._guardar_estado(estado)
        log.info("Listo → %s", destino)

        info = hb.leer_info(destino)
        sin_nombre = len(hb.pendientes(info)) if info else 0
        if sin_nombre:
            self.nota_de_voces()
            log.info(
                "Hay %d voz(ces) sin nombre. Para etiquetarlas: python -m transcriptor etiquetar \"%s\"",
                sin_nombre,
                destino,
            )
        if nota:
            texto = "Ya está el resumen."
            if sin_nombre:
                texto += f" {sin_nombre} voz(ces) por nombrar en «Voces por nombrar»."
            self.avisar(f"🎙️ {nota.stem}", texto, nota, tipo="grabacion")
        return destino

    def _etapa(self, texto: str) -> None:
        if self.al_etapa:
            try:
                self.al_etapa(texto)
            except Exception:
                log.debug("No se pudo anotar la etapa", exc_info=True)

    def _resumir(self, t: Transcripcion, destino: Path, nombre: str) -> Path | None:
        """Resume y, si hay bóveda, escribe la nota de Obsidian (la devuelve)."""
        if not t.segmentos:
            log.warning("La transcripción está vacía; no hay nada que resumir.")
            return None
        cfg_r = self.config["resumen"]
        modelo = cfg_r["ollama"]["modelo"] if cfg_r.get("motor") == "ollama" else cfg_r["modelo"]
        log.info("Generando resumen y mapa conceptual con %s (%s) ...", modelo, cfg_r.get("motor", "claude"))
        bov = self.boveda()
        fecha = obsidian._fecha(destino)
        extra = f"Fecha de la grabación: {obsidian.dia_largo(fecha.date())} ({fecha:%Y-%m-%d %H:%M})"
        if bov and (pista := bov.pista(self._personas_conocidas())):
            extra += "\n" + pista
        md = mod_resumir.resumir(t, cfg_r, nombre, self.cliente_claude, extra=extra)
        salida.guardar_resumen(md, destino)
        return self.a_obsidian(destino, md, t, nombre) if bov else None

    # --- segundo cerebro (Obsidian) ---
    def boveda(self) -> obsidian.Boveda | None:
        cfg = self.config["obsidian"]
        return obsidian.Boveda(cfg) if cfg["activo"] and cfg["boveda"] else None

    def avisar(self, titulo: str, texto: str = "", nota: Path | str | None = None, tipo: str = "") -> None:
        """Aviso para el celular (lo muestra la app de Android); nunca frena el procesamiento."""
        from .avisos import Avisos

        bov = self.boveda()
        if bov is None:
            return
        try:
            Avisos(bov.raiz).agregar(titulo, texto, nota, tipo)
        except Exception:
            log.exception("No se pudo dejar el aviso para el celular")

    def _personas_conocidas(self) -> list[str]:
        return sorted(self.biblioteca().personas)  # nombres de la biblioteca de voces (si la hay)

    def a_obsidian(self, destino: Path, md: str | None = None, t: Transcripcion | None = None,
                   origen: str = "") -> Path | None:
        """Escribe (o actualiza) la nota de Obsidian de una carpeta de salida ya resumida."""
        bov = self.boveda()
        resumen = destino / "resumen.md"
        if bov is None or (md is None and not resumen.exists()):
            return None
        md = md if md is not None else resumen.read_text(encoding="utf-8")
        t = t if t is not None else salida.cargar_transcripcion(destino)
        nota = bov.escribir(destino, md, t, origen)
        log.info("Nota en Obsidian → %s", nota)
        return nota

    def _separar_voces(self, ruta: Path, t: Transcripcion, destino: Path) -> None:
        cfg = self.config["hablantes"]
        log.info("Separando voces (quién habla) ...")
        inicio = time.time()
        audio = self._cargar_audio(ruta)
        turnos, huellas_crudas = self.diarizador.diarizar(audio)
        renombre = hb.asignar(t, turnos)
        huellas = {renombre[k]: v for k, v in huellas_crudas.items() if k in renombre}
        log.info("Voces separadas en %.0f s: %d hablante(s)", time.time() - inicio, len(renombre))

        bib = self.biblioteca()
        ident = bib.identificar(huellas, cfg["umbral_automatico"], cfg["umbral_sugerencia"])
        info = {"hablantes": {}}
        for etq in renombre.values():
            datos = ident.get(etq, {"nombre": None, "similitud": None, "estado": "desconocido"})
            info["hablantes"][etq] = {**datos, "confirmado": False, "huella": huellas.get(etq)}
            if datos["estado"] == "automatico":
                # Reconocida con confianza: también aprende de esta grabación
                bib.agregar(datos["nombre"], huellas[etq], f"{destino.name}/{etq}")
            log.info("  %s → %s", etq, _describir(datos))
        bib.guardar()

        t.hablantes = hb.nombres_a_mostrar(info)
        hb.escribir_info(destino, info)
        salida.guardar_transcripcion(t, destino)
        hb.guardar_muestras(audio, t, destino / "muestras")

    # --- etiquetado ---
    def carpetas_pendientes(self) -> list[Path]:
        if not self.salida.exists():
            return []
        return [
            c for c in sorted(self.salida.iterdir())
            if c.is_dir() and (info := hb.leer_info(c)) and hb.pendientes(info)
        ]

    def etiquetar(self, carpeta: Path, preguntar=input, mostrar=print, todos=False, con_resumen=None,
                  respuestas: dict[str, str] | None = None) -> bool:
        """Pregunta el nombre de cada voz pendiente. Devuelve True si algo cambió.

        Con `respuestas` ({HABLANTE_N: nombre, "" = aceptar la sugerencia, "-" = ignorar}) no pregunta:
        así se aplican los nombres escritos en Obsidian.
        """
        carpeta = Path(carpeta)
        info, t = hb.leer_info(carpeta), salida.cargar_transcripcion(carpeta)
        if not info or t is None:
            mostrar(f"{carpeta.name}: no tiene voces separadas (¿hablantes.activo está en true?).")
            return False
        etiquetas = list(info["hablantes"]) if todos else hb.pendientes(info)
        if not etiquetas:
            mostrar(f"{carpeta.name}: no hay voces por etiquetar.")
            return False

        bib = self.biblioteca()
        mostrar(f"\n=== {carpeta.name} ===")
        if bib.personas:
            mostrar("Personas conocidas: " + ", ".join(sorted(bib.personas)))
        pistas = _pistas_nombres(carpeta / "resumen.md")
        if pistas:
            mostrar("Pistas del resumen:\n" + pistas)

        cambios = False
        for etq in etiquetas:
            if respuestas is not None and etq not in respuestas:
                continue
            h = info["hablantes"][etq]
            mostrar("\n" + _ficha(t, etq, carpeta))
            actual = h.get("nombre")
            parecido = f" ({h['similitud']:.0%})" if h.get("similitud") is not None else ""
            if actual and h.get("confirmado"):
                mostrar(f"  Etiquetado como: {actual}")
            elif actual and h.get("estado") == "automatico":
                mostrar(f"  Reconocido automáticamente: {actual}{parecido}")
            elif actual:
                mostrar(f"  ¿Es {actual}?{parecido}")
            ayuda = f"Enter = {actual}" if actual else "Enter = dejar para después"
            if respuestas is not None:
                respuesta = respuestas[etq].strip()
            else:
                respuesta = preguntar(f"  Nombre de {etq} [{ayuda}, - = ignorar esta voz]: ").strip()

            if respuesta == "-":
                h.update(omitido=True, confirmado=False, nombre=None, estado="ignorado")
                bib.quitar_origen(f"{carpeta.name}/{etq}")
                cambios = True
                continue
            nombre = respuesta or actual
            if not nombre:
                continue
            if nombre != actual or not h.get("confirmado"):
                cambios = True
            h.update(nombre=nombre, confirmado=True, estado="confirmado", omitido=False)
            if h.get("huella"):
                bib.agregar(nombre, h["huella"], f"{carpeta.name}/{etq}")

        if not cambios:
            return False
        bib.guardar()
        hb.escribir_info(carpeta, info)
        t.hablantes = hb.nombres_a_mostrar(info)
        salida.guardar_transcripcion(t, carpeta)
        mostrar("Nombres guardados. La próxima vez estas voces se reconocerán solas.")

        con_resumen = self.config["resumen"]["activo"] if con_resumen is None else con_resumen
        if con_resumen:
            self._resumir(t, carpeta, carpeta.name)
        self.nota_de_voces()
        return True

    def carpetas_con_persona(self, nombre: str) -> list[Path]:
        if not self.salida.exists():
            return []
        return [
            c for c in sorted(self.salida.iterdir())
            if c.is_dir() and (info := hb.leer_info(c))
            and any(h.get("nombre") == nombre for h in info["hablantes"].values())
        ]

    def unir_personas(self, viejo: str, nuevo: str, con_resumen: bool | None = None) -> list[Path]:
        """Une dos nombres de la misma persona: huellas de voz, grabaciones, resúmenes y notas."""
        bib = self.biblioteca()
        if viejo in bib.personas:
            muestras = bib.personas.setdefault(nuevo, []) if viejo != nuevo else []
            muestras.extend(bib.personas.pop(viejo))
            del muestras[: -bib.max_muestras]
            bib.guardar()
        con_resumen = self.config["resumen"]["activo"] if con_resumen is None else con_resumen
        carpetas = self.carpetas_con_persona(viejo)
        for carpeta in carpetas:
            info = hb.leer_info(carpeta)
            for h in info["hablantes"].values():
                if h.get("nombre") == viejo:
                    h["nombre"] = nuevo
            hb.escribir_info(carpeta, info)
            t = salida.cargar_transcripcion(carpeta)
            if t is None:
                continue
            t.hablantes = hb.nombres_a_mostrar(info)
            salida.guardar_transcripcion(t, carpeta)
            if con_resumen:
                self._resumir(t, carpeta, carpeta.name)
            else:
                self.a_obsidian(carpeta, t=t)
        bov = self.boveda()
        if bov:
            vieja, nueva = bov.personas / f"{viejo}.md", bov.personas / f"{nuevo}.md"
            if viejo.lower() == nuevo.lower() and vieja.exists() and (not nueva.exists() or nueva.samefile(vieja)):
                # Solo cambian mayúsculas: en Windows es el mismo archivo; se renombra y se rehace la ficha
                texto = vieja.read_text(encoding="utf-8")
                vieja.rename(nueva)
                nueva.write_text(re.sub(r"^huella: \w+", "huella: renombrada", texto, count=1, flags=re.M)
                                 .replace(f"\n# {viejo}\n", f"\n# {nuevo}\n", 1), encoding="utf-8")
            else:
                bov.quitar_ficha_sin_tocar(bov.personas, viejo, "persona")
            if carpetas:
                bov._crear_ficha(bov.personas, nuevo, "persona")
        self.nota_de_voces()
        return carpetas

    def archivar_antiguos(self) -> None:
        """Saca de la entrada (y del celular) los audios procesados hace tiempo; quedan en el archivo del PC."""
        from .limpieza import archivar_procesados

        try:
            archivar_procesados(self)
        except Exception:
            log.exception("No se pudieron archivar los audios procesados")

    def fichas_personas(self) -> None:
        """Rehace en Obsidian las fichas de las personas que aparecieron en grabaciones nuevas."""
        from .fichas import Fichas

        try:
            Fichas(self).revisar()
        except Exception:
            log.exception("No se pudieron actualizar las fichas de personas")

    def fichas_temas(self) -> None:
        """Rehace en Obsidian las fichas de los temas que aparecieron en grabaciones nuevas."""
        from .fichas import Fichas

        try:
            Fichas(self, "tema").revisar()
        except Exception:
            log.exception("No se pudieron actualizar las fichas de temas")

    def recordar_pendientes(self, ahora: datetime | None = None) -> bool:
        """Una vez al día (desde `obsidian.hora_pendientes`), aviso con lo vencido y lo de hoy."""
        bov = self.boveda()
        ahora = ahora or datetime.now()
        if bov is None or ahora.hour < self.config["obsidian"].get("hora_pendientes", 7):
            return False
        estado_ruta = self.salida / ".recordatorio.json"
        try:
            estado = json.loads(estado_ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            estado = {}
        hoy = ahora.date()
        if estado.get("ultimo") == hoy.isoformat():
            return False
        try:
            vencidas, de_hoy = [], []
            for n in bov._leer_notas():
                for ok, x in n["tareas"]:
                    d = None if ok else obsidian.fecha_tarea(x)
                    if d and d < hoy:
                        vencidas.append(x)
                    elif d == hoy:
                        de_hoy.append(x)
            if vencidas or de_hoy:
                partes = [f"{len(de_hoy)} para hoy"] if de_hoy else []
                if vencidas:
                    partes.append(f"{len(vencidas)} vencida(s)")
                lista = [re.sub(r"\s*📅\s*\S+", "", x) for x in de_hoy + vencidas][:3]
                self.avisar(f"📌 Pendientes: {', '.join(partes)}", " · ".join(lista), bov.pendientes,
                            tipo="pendientes")
        except Exception:
            log.exception("No se pudo revisar los pendientes con fecha")
        self.salida.mkdir(parents=True, exist_ok=True)
        estado_ruta.write_text(json.dumps({"ultimo": hoy.isoformat()}), encoding="utf-8")
        return bool(vencidas or de_hoy)

    def resumen_semanal(self) -> None:
        """Genera en Obsidian los resúmenes de las semanas que ya terminaron."""
        from .semanal import Semanal

        try:
            Semanal(self).revisar()
        except Exception:
            log.exception("No se pudo generar el resumen semanal")

    def responder_preguntas(self) -> None:
        """Responde lo escrito en la nota "Preguntas" de Obsidian."""
        from .preguntas import Preguntas

        try:
            pr = Preguntas(self)
            if pr.revisar():
                self.avisar("💬 Tu pregunta tiene respuesta", "Ábrela en «Preguntas».", pr.nota, tipo="pregunta")
        except Exception:
            log.exception("No se pudo revisar la nota de preguntas de Obsidian")

    def buscar_en_grabaciones(self) -> None:
        """Hace las búsquedas escritas en la nota "Buscar" de Obsidian."""
        from .buscar import Buscar

        try:
            Buscar(self).revisar()
        except Exception:
            log.exception("No se pudo revisar la nota de búsqueda de Obsidian")

    def nota_de_voces(self, aplicar: bool = False) -> None:
        """Nota "Voces por nombrar" de Obsidian. Con `aplicar`, antes usa los nombres escritos en ella."""
        from .voces_obsidian import VocesObsidian

        try:
            v = VocesObsidian(self)
            v.sincronizar() if aplicar else v.escribir()
        except Exception:
            log.exception("No se pudo actualizar la nota de voces de Obsidian")


def _describir(d: dict) -> str:
    if d["estado"] == "automatico":
        return f"{d['nombre']} (reconocido, {d['similitud']:.0%})"
    if d["estado"] == "sugerido":
        return f"¿{d['nombre']}? ({d['similitud']:.0%}, pendiente de confirmar)"
    return "voz nueva, pendiente de etiquetar"


def _ficha(t: Transcripcion, etq: str, carpeta: Path) -> str:
    segs = [s for s in t.segmentos if s.hablante == etq]
    total = sum(s.fin - s.inicio for s in segs)
    n = len(segs)
    lineas = [f"{etq}: {n} {'intervención' if n == 1 else 'intervenciones'}, {_mmss(total)} hablando"]
    for s in sorted(segs, key=lambda s: s.fin - s.inicio, reverse=True)[:3]:
        texto = s.texto if len(s.texto) <= 110 else s.texto[:107] + "..."
        lineas.append(f"  [{_mmss(s.inicio)}] {texto}")
    muestra = carpeta / "muestras" / f"{etq}.wav"
    if muestra.exists():
        lineas.append(f"  Escuchar: {muestra}")
    return "\n".join(lineas)


def _pistas_nombres(resumen: Path) -> str:
    if not resumen.exists():
        return ""
    m = re.search(r"^## Posibles nombres\s*\n(.*?)(?=^## |\Z)", resumen.read_text(encoding="utf-8"), re.S | re.M)
    return m.group(1).strip() if m else ""


def _barra(fraccion: float) -> None:
    llenos = int(fraccion * 30)
    print(f"\r  [{'#' * llenos}{'.' * (30 - llenos)}] {fraccion:5.1%}", end="", file=sys.stderr, flush=True)
