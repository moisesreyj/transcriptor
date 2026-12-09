"""Mensajes de WhatsApp y Teams en el segundo cerebro: una nota por chat y por día.

Llegan del celular por Syncthing, dentro de la carpeta de entrada:

- ``mensajes/AAAA-MM-DD.jsonl``: los que la app de Android vio en las notificaciones (solo los
  que llegan, no los que uno envía).
- ``whatsapp/*.txt`` o ``*.zip``: chats exportados desde WhatsApp ("Exportar chat"), con todo el
  historial, también lo que uno escribió.
- ``whatsapp/audios/``: las notas de voz de esos chats ("Incluir archivos"). Se transcriben con
  Whisper (sin resumen) y el texto queda debajo del mensaje.
- ``whatsapp/audios/`` también recibe, sin exportar nada, las notas de voz que la app copia de la
  carpeta de WhatsApp. No traen chat: se buscan en el aviso "🎤 Mensaje de voz" de la misma hora
  (``notas_de_voz.jsonl`` guarda la hora original de cada una). Si no se sabe de qué chat son,
  quedan en la nota "Notas de voz sin chat" del día.

Si un mensaje está en los dos, queda el del chat exportado. Las notas se rehacen cuando cambia
alguno de esos archivos.
"""
from __future__ import annotations

import json
import logging
import re
import tempfile
import threading
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

from . import obsidian

log = logging.getLogger("transcriptor")

PREFIJOS = ("chat de whatsapp con ", "whatsapp chat with ", "whatsapp chat - ", "conversa do whatsapp com ")
_INVISIBLES = dict.fromkeys(map(ord, "‎‏‪‬﻿"))
_ESPACIOS = {0x202F: " ", 0x00A0: " "}
# 8/12/26, 20:30 - Ana: hola      |  [8/12/26, 8:30:15 p. m.] Ana: hola
AUDIOS = {".opus", ".ogg", ".m4a", ".mp3", ".aac", ".amr", ".wav"}
# "PTT-20261208-WA0003.opus (archivo adjunto)"  |  "<adjunto: 00000012-AUDIO-2026-12-08-20-30-15.opus>"
_ADJUNTO = re.compile(r"([^\s<>:/\\]+\.(?:opus|ogg|m4a|mp3|aac|amr|wav))\b", re.I)
SIN_CHAT = "Notas de voz sin chat"
INDICE = "notas_de_voz.jsonl"  # hora original de las notas de voz que copia la app
VENTANA = 120  # segundos entre el aviso "🎤 Mensaje de voz" y el archivo para considerarlos el mismo
DUDA = 15  # si otro chat tuvo un aviso de voz a menos de esto de diferencia, no se sabe de cuál es
_PTT = re.compile(r"^(?:PTT|AUD)-(\d{4})(\d{2})(\d{2})-WA", re.I)
_AVISO_VOZ = re.compile(r"^\s*🎤|mensaje de voz|nota de voz|voice message|mensagem de voz", re.I)
_AUDIO_OMITIDO = re.compile(r"audio omitid|audio omitted|áudio omitido", re.I)
_CABECERA = re.compile(
    r"^\[?(\d{1,2})[/.](\d{1,2})[/.](\d{2,4}),?\s+(\d{1,2}):(\d{2})(?::\d{2})?\s*([ap])?\.?\s*(?:m\.?)?\s*(?:\]\s*|-\s+)(.*)$",
    re.I,
)


@dataclass
class Mensaje:
    app: str
    chat: str
    de: str
    texto: str
    momento: datetime
    exportado: bool = False
    audio: str = ""  # nota de voz (nombre del archivo): la del chat exportado o la que se le asignó
    sin_hora: bool = False  # nota de voz sin chat de la que solo se sabe el día

    def clave(self) -> tuple:
        """Para reconocer el mismo mensaje visto en la notificación y en el chat exportado."""
        return (self.app, self.chat.casefold(), self.momento.replace(second=0, microsecond=0),
                " ".join(self.texto.split()))


# --------------------------------------------------------------------------- leer
def leer_notificaciones(ruta: Path) -> list[Mensaje]:
    """Líneas JSON que escribe la app de Android. Ignora una última línea a medio copiar."""
    res = []
    for linea in ruta.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            d = json.loads(linea)
            res.append(Mensaje(d["app"], d["chat"], d.get("de") or d["chat"], d["texto"],
                               datetime.fromtimestamp(int(d["ts"]) / 1000)))
        except (ValueError, KeyError, TypeError):
            continue
    return res


def nombre_chat(archivo: str) -> str:
    nombre = Path(archivo).stem
    for prefijo in PREFIJOS:
        if nombre.lower().startswith(prefijo):
            return nombre[len(prefijo):].strip()
    return nombre.strip()


def _texto_exportado(ruta: Path) -> str:
    if ruta.suffix.lower() != ".zip":
        return ruta.read_text(encoding="utf-8-sig", errors="replace")
    with zipfile.ZipFile(ruta) as z:
        txts = [n for n in z.namelist() if n.lower().endswith(".txt") and not n.startswith("__MACOSX")]
        if not txts:
            return ""
        txts.sort(key=lambda n: (not Path(n).name.lower().startswith(("chat", "_chat", "whatsapp")), n))
        return z.read(txts[0]).decode("utf-8-sig", errors="replace")


def leer_exportado(ruta: Path, app: str = "WhatsApp") -> list[Mensaje]:
    """Chat exportado de WhatsApp (Android o iPhone, en español o inglés)."""
    chat = nombre_chat(ruta.name)
    crudos: list[list] = []  # [dia, mes, año, hora, minuto, ampm, resto]
    for linea in _texto_exportado(ruta).translate(_INVISIBLES).translate(_ESPACIOS).splitlines():
        m = _CABECERA.match(linea)
        if m:
            crudos.append([*m.groups()[:6], m.group(7)])
        elif crudos:
            crudos[-1][6] += "\n" + linea
    # ¿Día/mes o mes/día? Lo decide cualquier número mayor que 12; si no, día/mes (español)
    mes_primero = (not any(int(c[0]) > 12 for c in crudos)) and any(int(c[1]) > 12 for c in crudos)
    res = []
    for a, b, anio, h, mi, ampm, resto in crudos:
        dia, mes = (int(b), int(a)) if mes_primero else (int(a), int(b))
        hora = int(h)
        if ampm:
            hora = hora % 12 + (12 if ampm.lower() == "p" else 0)
        try:
            momento = datetime(2000 + int(anio) if len(anio) == 2 else int(anio), mes, dia, hora, int(mi))
        except ValueError:
            continue
        if ": " not in resto:
            continue  # avisos del sistema ("Los mensajes están cifrados...", "Juan se unió")
        de, texto = resto.split(": ", 1)
        if texto.strip():
            m = _ADJUNTO.search(texto)
            res.append(Mensaje(app, chat, de.strip(), texto.strip(), momento, exportado=True,
                               audio=m.group(1) if m else ""))
    return res


# --------------------------------------------------------------------------- notas de voz sueltas
def es_aviso_de_voz(m: Mensaje) -> bool:
    """Notificación de WhatsApp de una nota de voz ("🎤 Mensaje de voz (0:12)")."""
    return not m.exportado and m.app.startswith("WhatsApp") and bool(_AVISO_VOZ.search(m.texto))


def leer_indice(rutas: list[Path]) -> dict[str, datetime]:
    """Hora original de cada nota de voz copiada por la app (``notas_de_voz.jsonl``)."""
    horas = {}
    for ruta in rutas:
        try:
            lineas = ruta.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for linea in lineas:
            try:
                d = json.loads(linea)
                horas[str(d["archivo"])] = datetime.fromtimestamp(int(d["ts"]) / 1000)
            except (ValueError, KeyError, TypeError, OSError):
                continue
    return horas


def hora_de_audio(ruta: Path, indice: dict[str, datetime]) -> tuple[datetime | None, date]:
    """Cuándo llegó (o se grabó) la nota de voz: la hora que anotó la app o la fecha de modificación.

    Si no coincide con la fecha del nombre (``PTT-AAAAMMDD-WA0001.opus``), la hora no es confiable:
    se devuelve ``(None, fecha del nombre)``.
    """
    try:
        momento = indice.get(ruta.name) or datetime.fromtimestamp(ruta.stat().st_mtime)
    except OSError:
        momento = None
    m = _PTT.match(ruta.name)
    try:
        dia = date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
    except ValueError:
        dia = None
    if momento is None:
        return None, dia or date.today()
    if dia and momento.date() != dia:
        return None, dia
    return momento, momento.date()


def asignar_voces(sueltos: list[tuple[str, datetime | None, date]], avisados: list[Mensaje]) -> list[Mensaje]:
    """Pone cada nota de voz suelta en el aviso "🎤 Mensaje de voz" más cercano (``m.audio``).

    Cada aviso recibe a lo más una nota, y solo si llegaron con menos de ``VENTANA`` segundos de
    diferencia. Si dos chats tuvieron un aviso de voz casi a la misma hora, no se adivina. Devuelve
    las que quedaron sin chat, como mensajes de la nota ``SIN_CHAT``.
    """
    candidatos, vistos = [], set()
    for m in avisados:
        exacta = (m.app, m.chat, m.de, m.momento, m.texto)
        if es_aviso_de_voz(m) and not m.audio and exacta not in vistos:
            vistos.add(exacta)
            candidatos.append(m)
    pares = sorted(
        (abs((m.momento - hora).total_seconds()), i, j)
        for i, (_, hora, _) in enumerate(sueltos) if hora
        for j, m in enumerate(candidatos) if abs((m.momento - hora).total_seconds()) <= VENTANA
    )
    hechos, usados = set(), set()
    for dif, i, j in pares:
        if i in hechos or j in usados:
            continue
        chat = (candidatos[j].app, candidatos[j].chat.casefold())
        if any(i2 == i and j2 not in usados and (candidatos[j2].app, candidatos[j2].chat.casefold()) != chat
               and d2 - dif < DUDA for d2, i2, j2 in pares):
            hechos.add(i)  # ambigua: queda sin chat
            continue
        candidatos[j].audio = sueltos[i][0]
        hechos.add(i)
        usados.add(j)
    asignadas = {m.audio for m in candidatos}
    return [
        Mensaje("WhatsApp", SIN_CHAT, "", f"Nota de voz ({nombre})",
                hora or datetime.combine(dia, time()), audio=nombre, sin_hora=hora is None)
        for nombre, hora, dia in sueltos if nombre not in asignadas
    ]


# --------------------------------------------------------------------------- unir
def unir(notificados: list[Mensaje], exportados: list[Mensaje]) -> list[Mensaje]:
    """Todos los mensajes, sin repetir los que aparecen en la notificación y en el chat exportado."""
    claves = {m.clave() for m in exportados}
    # Notas de voz del chat exportado, para reconocer su aviso "🎤 Mensaje de voz"
    voces: dict[tuple, list[Mensaje]] = defaultdict(list)
    for m in exportados:
        if m.audio or _AUDIO_OMITIDO.search(m.texto):
            voces[m.clave()[:3]].append(m)
    vistos, res = set(), list(exportados)
    for m in notificados:
        exacta = (m.app, m.chat, m.de, m.momento, m.texto)
        if m.clave() in claves or exacta in vistos:
            continue
        if es_aviso_de_voz(m) and voces.get(m.clave()[:3]):
            e = voces[m.clave()[:3]].pop(0)
            if not e.audio:  # exportado sin archivos: se queda con el audio que trajo la app
                e.audio = m.audio
            continue
        vistos.add(exacta)
        res.append(m)
    return sorted(res, key=lambda m: m.momento)


def _ruta_nota(raiz: Path, app: str, chat: str, dia: date) -> Path:
    nombre = obsidian.nombre_valido(chat) or "Sin nombre"
    return raiz / obsidian.nombre_valido(app) / nombre / f"{nombre} {dia:%Y-%m-%d}.md"


def nota_del_dia(app: str, chat: str, dia: date, mensajes: list[Mensaje],
                 voces: dict[str, str] | None = None, pendientes: set[str] = frozenset()) -> str:
    """Nota de un chat en un día. ``voces``: transcripción de cada nota de voz por nombre de archivo."""
    voces = voces or {}
    lineas = [
        "---",
        "tipo: mensajes",
        obsidian.GENERADO,
        f"app: {app}",
        f"chat: {json.dumps(chat, ensure_ascii=False)}",
        f"fecha: {dia:%Y-%m-%d}",
        *obsidian._yaml_lista("personas", [p.replace('"', "'") for p in sorted({m.de for m in mensajes if m.de})]),
        "---",
        f"# {chat} — {obsidian.dia_largo(dia)}",
        "",
    ]
    for m in mensajes:
        texto = m.texto.replace("\n", "\n  ")
        hora = "--:--" if m.sin_hora else f"{m.momento:%H:%M}"
        lineas.append(f"- **{hora}** {m.de}: {texto}" if m.de else f"- **{hora}** {texto}")
        if m.audio in voces:
            lineas.append(f"  > 🎤 {' '.join(voces[m.audio].split())}")
        elif m.audio in pendientes:
            lineas.append("  > 🎤 *(transcribiendo...)*")
    return "\n".join(lineas) + "\n"


# --------------------------------------------------------------------------- en la bóveda
class Mensajes:
    def __init__(self, config: dict):
        self.cfg = config.get("mensajes", {})
        cfg_o = config.get("obsidian", {})
        self.raiz = (Path(cfg_o["boveda"]).expanduser() / self.cfg.get("carpeta", "Mensajes")
                     if cfg_o.get("activo") and cfg_o.get("boveda") else None)
        self.origen = Path(self.cfg.get("origen") or config["carpeta_entrada"]).expanduser()
        self.estado_ruta = Path(config["carpeta_salida"]) / ".mensajes.json"
        self.voces_ruta = Path(config["carpeta_salida"]) / ".notas_de_voz.json"
        self.pendientes: list[str] = []  # notas de voz por transcribir (las calcula revisar())
        self._audios: dict[str, Path | tuple[Path, str]] = {}
        self._cerrojo = threading.Lock()

    @property
    def activo(self) -> bool:
        return bool(self.cfg.get("activo", True) and self.raiz)

    def fuentes(self) -> tuple[list[Path], list[Path]]:
        """Archivos de notificaciones y chats exportados que llegaron del celular."""
        notificaciones, exportados, _, _ = self._buscar()
        return notificaciones, exportados

    def _buscar(self) -> tuple[list[Path], list[Path], list[Path], list[Path]]:
        notificaciones, exportados, audios, indices = [], [], [], []
        if not self.origen.is_dir():
            return notificaciones, exportados, audios, indices
        for ruta in self.origen.rglob("*"):
            partes = ruta.relative_to(self.origen).parts
            if any(p.startswith(".") or p.startswith("~syncthing~") for p in partes) or not ruta.is_file():
                continue
            carpeta, ext = ruta.parent.name.lower(), ruta.suffix.lower()
            if carpeta == "mensajes" and ext == ".jsonl":
                notificaciones.append(ruta)
            elif carpeta == "whatsapp" and ext in (".txt", ".zip"):
                exportados.append(ruta)
            elif ext in AUDIOS and any(p.lower() == "whatsapp" for p in partes[:-1]):
                audios.append(ruta)
            elif ruta.name == INDICE and any(p.lower() == "whatsapp" for p in partes[:-1]):
                indices.append(ruta)
        return sorted(notificaciones), sorted(exportados), sorted(audios), sorted(indices)

    # --- notas de voz ---
    def voces(self) -> dict[str, str]:
        try:
            return json.loads(self.voces_ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _indice_audios(self, audios: list[Path], exportados: list[Path]) -> dict:
        indice: dict[str, Path | tuple[Path, str]] = {}
        for ruta in exportados:
            if ruta.suffix.lower() == ".zip":
                try:
                    with zipfile.ZipFile(ruta) as z:
                        for n in z.namelist():
                            if Path(n).suffix.lower() in AUDIOS:
                                indice.setdefault(Path(n).name, (ruta, n))
                except (OSError, zipfile.BadZipFile):
                    pass
        indice.update({r.name: r for r in audios})
        return indice

    def transcribir_pendientes(self, motor, seguir=lambda: True) -> int:
        """Transcribe las notas de voz que faltan (una a una; para si ``seguir()`` da False)."""
        hechas = 0
        for nombre in list(self.pendientes):
            if not seguir():
                break
            fuente = self._audios.get(nombre)
            if fuente is None:
                continue
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    if isinstance(fuente, tuple):
                        zip_ruta, miembro = fuente
                        ruta = Path(tmp) / nombre
                        with zipfile.ZipFile(zip_ruta) as z:
                            ruta.write_bytes(z.read(miembro))
                    else:
                        ruta = fuente
                    texto = motor.transcribir(ruta).texto.strip() or "(sin voz)"
            except Exception as e:
                log.warning("No se pudo transcribir la nota de voz %s: %s", nombre, e)
                texto = "(no se pudo transcribir)"
            voces = self.voces()
            voces[nombre] = texto
            self.voces_ruta.parent.mkdir(parents=True, exist_ok=True)
            self.voces_ruta.write_text(json.dumps(voces, ensure_ascii=False, indent=0), encoding="utf-8")
            if nombre in self.pendientes:  # revisar() pudo rehacer la lista mientras tanto
                self.pendientes.remove(nombre)
            hechas += 1
        if hechas:
            log.info("Mensajes: %d nota(s) de voz transcrita(s)", hechas)
        return hechas

    @staticmethod
    def _firma(rutas: list[Path]) -> dict:
        firma = {}
        for r in rutas:
            try:
                st = r.stat()
                firma[str(r)] = [st.st_mtime_ns, st.st_size]
            except OSError:
                pass
        return firma

    def revisar(self, forzar: bool = False) -> list[Path]:
        """Rehace las notas si llegaron mensajes o chats nuevos. Devuelve las notas que cambiaron."""
        if not self.activo:
            return []
        with self._cerrojo:  # lo llaman "vigilar" y el hilo de las notas de voz
            return self._revisar(forzar)

    def _revisar(self, forzar: bool) -> list[Path]:
        notificaciones, exportados, audios, indices = self._buscar()
        firma = self._firma(notificaciones + exportados + audios + indices + [self.voces_ruta])
        try:
            previa = json.loads(self.estado_ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previa = None
        if not forzar and firma == previa:
            return []
        avisados: list[Mensaje] = []
        for ruta in notificaciones:
            avisados += leer_notificaciones(ruta)
        completos: list[Mensaje] = []
        for ruta in exportados:
            try:
                completos += leer_exportado(ruta)
            except (OSError, zipfile.BadZipFile) as e:
                log.warning("No se pudo leer el chat %s: %s", ruta.name, e)
        self._audios = self._indice_audios(audios, exportados)
        # Notas de voz que copió la app sin chat: las que no vienen en un chat exportado
        en_chats = {m.audio for m in completos if m.audio}
        horas = leer_indice(indices)
        sueltos = {r.name: (r.name, *hora_de_audio(r, horas)) for r in audios if r.name not in en_chats}
        sin_chat = asignar_voces(list(sueltos.values()), avisados)
        todos = unir(avisados, completos) + sin_chat
        voces = self.voces()
        self.pendientes = list(dict.fromkeys(
            m.audio for m in todos if m.audio in self._audios and m.audio not in voces))
        por_dia: dict[tuple, list[Mensaje]] = defaultdict(list)
        for m in sorted(todos, key=lambda m: m.momento):
            por_dia[(m.app, m.chat, m.momento.date())].append(m)
        cambiadas = []
        for (app, chat, dia), lista in por_dia.items():
            ruta = _ruta_nota(self.raiz, app, chat, dia)
            contenido = nota_del_dia(app, chat, dia, lista, voces, set(self.pendientes))
            if not ruta.exists() or ruta.read_text(encoding="utf-8") != contenido:
                obsidian._escribir_si_cambia(ruta, contenido)
                cambiadas.append(ruta)
        self.estado_ruta.parent.mkdir(parents=True, exist_ok=True)
        self.estado_ruta.write_text(json.dumps(firma), encoding="utf-8")
        if cambiadas:
            log.info("Mensajes: %d nota(s) de chats actualizadas en %s", len(cambiadas), self.raiz)
        return cambiadas
