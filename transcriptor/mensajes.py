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
- ``whatsapp/imagenes/``: fotos que la app copia sola de la carpeta de WhatsApp, solo las que
  llegaron con el aviso "📷 Foto" de un chat elegido (``whatsapp/chats_con_archivos.json``). Se
  ponen en el aviso de la misma hora (``imagenes.jsonl`` guarda la hora original); si no se sabe
  de qué chat son, no se guardan.
- ``whatsapp/archivos/<chat>/``: fotos, videos y documentos de los chats que la persona eligió en
  la app. Se copian a la bóveda, junto a las notas del chat, y se muestran en el mensaje.
- Los chats de Teams del trabajo, completos, llegan aparte por OneDrive (ver ``teams.py``).

Si un mensaje está en los dos, queda el del chat exportado. Las notas se rehacen cuando cambia
alguno de esos archivos.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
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
_ADJUNTO = re.compile(
    r"^\s*(?:(?P<android>[^\n<>:/\\]+?\.[A-Za-z0-9]{2,5}) \((?:archivo adjunto|file attached)\)"
    r"|<(?:adjunto|attached): (?P<ios>[^\n<>:/\\]+?)>)", re.I)
# Lo que Obsidian puede mostrar dentro de la nota (el resto queda como enlace)
EMBEBIBLES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".avif",
              ".mp4", ".webm", ".ogv", ".mov", ".mkv", ".pdf"}
SIN_CHAT = "Notas de voz sin chat"
INDICE = "notas_de_voz.jsonl"  # hora original de las notas de voz que copia la app
INDICE_FOTOS = "imagenes.jsonl"  # y de las fotos
ELEGIDOS = "chats_con_archivos.json"  # chats de los que se guardan fotos (los elige la persona en la app)
IMAGENES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic"}
VENTANA = 120  # segundos entre el aviso "🎤 Mensaje de voz" y el archivo para considerarlos el mismo
DUDA = 15  # si otro chat tuvo un aviso de voz a menos de esto de diferencia, no se sabe de cuál es
_PTT = re.compile(r"^(?:PTT|AUD|IMG|VID|STK)-(\d{4})(\d{2})(\d{2})-WA", re.I)
_AVISO_VOZ = re.compile(r"^\s*🎤|mensaje de voz|nota de voz|voice message|mensagem de voz", re.I)
_AUDIO_OMITIDO = re.compile(r"audio omitid|audio omitted|áudio omitido", re.I)
_AVISO_FOTO = re.compile(r"^\s*(?:📷|📸)|^\s*(?:foto|photo|imagen|image)\s*$", re.I)
_FOTO_OMITIDA = re.compile(r"imagen omitida|image omitted|imagem ocultada|multimedia omitid|media omitted", re.I)


def adjunto_de(texto: str) -> str:
    """Nombre del archivo adjunto de un mensaje exportado, o "" si no tiene."""
    m = _ADJUNTO.match(texto)
    return (m.group("android") or m.group("ios")).strip() if m else ""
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
    archivo: str = ""  # foto, video o documento adjunto (nombre del archivo)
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
            app, chat, de = d["app"], _limpio(d["chat"]), _limpio(d.get("de") or d["chat"])
            if chat.casefold() in _AVISOS_DE_LA_APP or _AVISO_DEL_SISTEMA.search(chat):
                continue  # "Comprobando si hay mensajes nuevos", "No se pudo completar la copia de seguridad"
            if _CODIGO.search(d["texto"]):
                continue  # códigos de verificación: no sirven y no deben guardarse
            if AVISO_BOT.search(d["texto"]):
                continue  # "Juan added read.ai meeting notes to the meeting...": aviso automático
            res.append(Mensaje(app, chat, de, d["texto"], datetime.fromtimestamp(int(d["ts"]) / 1000)))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return res


# Notificaciones de la propia app, no de un chat
_AVISOS_DE_LA_APP = {"whatsapp", "whatsapp business", "teams", "microsoft teams"}
# Avisos de WhatsApp que llegan con su propio título, como si fueran un chat
_AVISO_DEL_SISTEMA = re.compile(
    r"copia de seguridad|backup|ubicaci[oó]n en tiempo real|live location|localiza[cç][aã]o em tempo real",
    re.I)
# Avisos automáticos de bots de reuniones en Teams
AVISO_BOT = re.compile(r"added read\.ai meeting notes|agregó las notas de reunión de read\.ai", re.I)
_CODIGO = re.compile(r"c[oó]digo de (?:verificaci[oó]n|seguridad|acceso)|verification code|security code"
                     r"|c[oó]digo de verifica[cç][aã]o", re.I)


def _limpio(nombre: str) -> str:
    """Sin las marcas invisibles de dirección (U+200E) ni espacios raros que WhatsApp pone a veces."""
    return " ".join(nombre.translate(_INVISIBLES).translate(_ESPACIOS).split())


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
            adjunto = adjunto_de(texto)
            es_audio = Path(adjunto).suffix.lower() in AUDIOS
            res.append(Mensaje(app, chat, de.strip(), texto.strip(), momento, exportado=True,
                               audio=adjunto if es_audio else "", archivo="" if es_audio else adjunto))
    return res


# --------------------------------------------------------------------------- notas de voz sueltas
def es_aviso_de_voz(m: Mensaje) -> bool:
    """Notificación de WhatsApp de una nota de voz ("🎤 Mensaje de voz (0:12)")."""
    return not m.exportado and m.app.startswith("WhatsApp") and bool(_AVISO_VOZ.search(m.texto))


def leer_elegidos(rutas: list[Path]) -> set[str]:
    """Chats de los que se guardan fotos (``chats_con_archivos.json``, lo escribe la app)."""
    res = set()
    for ruta in rutas:
        try:
            res |= {str(c).casefold() for c in json.loads(ruta.read_text(encoding="utf-8"))["chats"]}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return res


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


def es_aviso_de_foto(m: Mensaje) -> bool:
    """Notificación de WhatsApp de una foto ("📷 Foto", o "📷 texto" si trae descripción)."""
    return not m.exportado and m.app.startswith("WhatsApp") and bool(_AVISO_FOTO.search(m.texto))


def asignar_fotos(sueltas: list[tuple[str, datetime | None, date]], avisados: list[Mensaje],
                  elegidos: set[str]) -> list[Mensaje]:
    """Pone cada foto que copió la app en el aviso "📷 Foto" más cercano de un chat elegido.

    Un aviso puede recibir varias fotos (las que llegan juntas): la primera queda en el aviso y las
    demás como mensajes nuevos. Si dos chats tuvieron un aviso de foto casi a la misma hora, o la
    foto no es de un chat elegido, no se guarda. Devuelve los mensajes nuevos.
    """
    candidatos = [m for m in avisados if es_aviso_de_foto(m) and m.chat.casefold() in elegidos]
    otros = [m for m in avisados if es_aviso_de_foto(m) and m.chat.casefold() not in elegidos]
    extra = []
    for nombre, hora, _ in sorted(sueltas, key=lambda x: (x[1] or datetime.min, x[0])):
        if hora is None:
            continue
        cerca = sorted((abs((m.momento - hora).total_seconds()), i) for i, m in enumerate(candidatos)
                       if abs((m.momento - hora).total_seconds()) <= VENTANA)
        if not cerca:
            continue
        dif, i = cerca[0]
        m = candidatos[i]
        chat = (m.app, m.chat.casefold())
        dudosos = [c for d, j in cerca if d - dif < DUDA for c in [candidatos[j]]] + [
            o for o in otros if abs(abs((o.momento - hora).total_seconds()) - dif) < DUDA]
        if any((c.app, c.chat.casefold()) != chat for c in dudosos):
            continue  # ambigua
        if not m.archivo:
            m.archivo = nombre
        else:
            extra.append(Mensaje(m.app, m.chat, m.de, "📷", m.momento, archivo=nombre))
    return extra


# --------------------------------------------------------------------------- unir
def unir(notificados: list[Mensaje], exportados: list[Mensaje]) -> list[Mensaje]:
    """Todos los mensajes, sin repetir los que aparecen en la notificación y en el chat exportado."""
    claves = {m.clave() for m in exportados}
    # Notas de voz del chat exportado, para reconocer su aviso "🎤 Mensaje de voz"
    voces: dict[tuple, list[Mensaje]] = defaultdict(list)
    fotos: dict[tuple, list[Mensaje]] = defaultdict(list)
    for m in exportados:
        if m.audio or _AUDIO_OMITIDO.search(m.texto):
            voces[m.clave()[:3]].append(m)
        elif Path(m.archivo).suffix.lower() in IMAGENES or _FOTO_OMITIDA.search(m.texto):
            fotos[m.clave()[:3]].append(m)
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
        if (es_aviso_de_foto(m) or (m.archivo and m.texto == "📷")) and fotos.get(m.clave()[:3]):
            e = fotos[m.clave()[:3]].pop(0)
            if not e.archivo:  # exportado sin archivos: se queda con la foto que trajo la app
                e.archivo = m.archivo
            continue
        vistos.add(exacta)
        res.append(m)
    return sorted(res, key=lambda m: m.momento)


def _carpeta_chat(raiz: Path, app: str, chat: str) -> Path:
    return raiz / obsidian.nombre_valido(app) / (obsidian.nombre_valido(chat) or "Sin nombre")


def _ruta_nota(raiz: Path, app: str, chat: str, dia: date) -> Path:
    carpeta = _carpeta_chat(raiz, app, chat)
    return carpeta / f"{carpeta.name} {dia:%Y-%m-%d}.md"


def nota_del_dia(app: str, chat: str, dia: date, mensajes: list[Mensaje],
                 voces: dict[str, str] | None = None, pendientes: set[str] = frozenset(),
                 archivos: set[str] = frozenset(), descripciones: dict[str, str] | None = None) -> str:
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
        if m.archivo in archivos:
            lineas.append(f"  {'!' if Path(m.archivo).suffix.lower() in EMBEBIBLES else ''}[[{m.archivo}]]")
            if (descripciones or {}).get(m.archivo):
                lineas.append(f"  > 🖼️ {descripciones[m.archivo]}")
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
        self.fotos_ruta = Path(config["carpeta_salida"]) / ".fotos.json"  # descripción de cada foto
        self.teams_nombres_ruta = Path(config["carpeta_salida"]) / ".teams_chats.json"  # id → nombre del chat
        self.cfg_resumen = config.get("resumen", {})
        self.fotos_pendientes: list[str] = []  # fotos por describir (las calcula revisar())
        self._fotos: dict[str, Path] = {}  # nombre → copia en la bóveda
        self.pendientes: list[str] = []  # notas de voz por transcribir (las calcula revisar())
        self._audios: dict[str, Path | tuple[Path, str]] = {}
        self._cerrojo = threading.Lock()

    @property
    def activo(self) -> bool:
        return bool(self.cfg.get("activo", True) and self.raiz)

    def fuentes(self) -> tuple[list[Path], list[Path]]:
        """Archivos de notificaciones y chats exportados que llegaron del celular."""
        notificaciones, exportados, *_ = self._buscar()
        return notificaciones, exportados

    def _buscar(self) -> tuple[list[Path], ...]:
        notificaciones, exportados, audios, indices, archivos, imagenes = [], [], [], [], [], []
        if not self.origen.is_dir():
            return notificaciones, exportados, audios, indices, archivos, imagenes
        for ruta in self.origen.rglob("*"):
            partes = ruta.relative_to(self.origen).parts
            if any(p.startswith(".") or p.startswith("~syncthing~") for p in partes) or not ruta.is_file():
                continue
            carpeta, ext = ruta.parent.name.lower(), ruta.suffix.lower()
            if carpeta == "mensajes" and ext == ".jsonl":
                notificaciones.append(ruta)
            elif carpeta == "whatsapp" and ext in (".txt", ".zip"):
                exportados.append(ruta)
            elif any(p.lower() == "whatsapp" for p in partes[:-1]):
                if ext in AUDIOS:
                    audios.append(ruta)
                elif ruta.name in (INDICE, INDICE_FOTOS, ELEGIDOS):
                    indices.append(ruta)
                elif any(p.lower() == "archivos" for p in partes[:-1]):
                    archivos.append(ruta)
                elif carpeta == "imagenes" and ext in IMAGENES:
                    imagenes.append(ruta)
        return (sorted(notificaciones), sorted(exportados), sorted(audios), sorted(indices), sorted(archivos),
                sorted(imagenes))

    def _copiar_archivo(self, fuente: Path, app: str, chat: str) -> bool:
        """Copia una foto, video o documento junto a las notas del chat (una sola vez)."""
        destino = _carpeta_chat(self.raiz, app, chat) / "archivos" / fuente.name
        try:
            if not destino.exists() or destino.stat().st_size != fuente.stat().st_size:
                destino.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fuente, destino)
            return True
        except OSError as e:
            log.warning("No se pudo copiar %s a la bóveda: %s", fuente.name, e)
            return False

    # --- notas de voz ---
    def voces(self) -> dict[str, str]:
        try:
            return json.loads(self.voces_ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    # --- descripción de las fotos ---
    def descripciones(self) -> dict[str, str]:
        try:
            return json.loads(self.fotos_ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @property
    def describe_fotos(self) -> bool:
        return bool(self.cfg.get("describir_fotos", True)) and self.cfg_resumen.get("motor", "claude") == "claude"

    def describir_pendientes(self, cliente=None, seguir=lambda: True) -> int:
        """Describe con Claude las fotos de los chats que faltan (para si ``seguir()`` da False)."""
        from . import fotos

        hechas = 0
        for nombre in list(self.fotos_pendientes):
            if not seguir():
                break
            ruta = self._fotos.get(nombre)
            if ruta is None:
                continue
            try:
                texto = fotos.describir(ruta, self.cfg.get("modelo_fotos") or fotos.MODELO, cliente)
            except fotos.SinDescripcion as e:
                log.info("Foto %s sin descripción: %s", nombre, e)
                texto = ""
            except Exception as e:  # red, cuota...: se reintenta en la próxima vuelta
                log.warning("No se pudo describir la foto %s: %s", nombre, e)
                break
            descripciones = self.descripciones()
            descripciones[nombre] = texto
            self.fotos_ruta.parent.mkdir(parents=True, exist_ok=True)
            self.fotos_ruta.write_text(json.dumps(descripciones, ensure_ascii=False, indent=0), encoding="utf-8")
            if nombre in self.fotos_pendientes:
                self.fotos_pendientes.remove(nombre)
            hechas += 1
        if hechas:
            log.info("Fotos de WhatsApp: %d descrita(s)", hechas)
        return hechas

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

    def carpeta_teams(self) -> Path | None:
        """Donde OneDrive deja los chats de Teams que guarda el flujo de Power Automate."""
        from . import teams

        if self.cfg.get("teams_carpeta"):
            return Path(self.cfg["teams_carpeta"]).expanduser()
        return teams.carpeta_por_defecto()

    def _mensajes_teams(self, leidos: list, avisados: list[Mensaje]) -> list[Mensaje]:
        from . import teams

        try:
            nombres = json.loads(self.teams_nombres_ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            nombres = {}
        antes = dict(nombres)
        res = teams.nombrar(leidos, avisados, self.cfg.get("teams_yo", ""), nombres)
        if nombres != antes:
            self.teams_nombres_ruta.parent.mkdir(parents=True, exist_ok=True)
            self.teams_nombres_ruta.write_text(json.dumps(nombres, ensure_ascii=False, indent=0), encoding="utf-8")
        return res

    def _revisar(self, forzar: bool) -> list[Path]:
        from . import teams

        notificaciones, exportados, audios, indices, archivos, imagenes = self._buscar()
        rutas_teams, leidos_teams = teams.leer_carpeta(self.carpeta_teams())
        firma = self._firma(notificaciones + exportados + audios + indices + archivos + imagenes
                            + rutas_teams + [self.voces_ruta, self.fotos_ruta])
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
        completos += self._mensajes_teams(leidos_teams, avisados)
        self._audios = self._indice_audios(audios, exportados)
        # Notas de voz que copió la app sin chat: las que no vienen en un chat exportado
        en_chats = {m.audio for m in completos if m.audio}
        horas = leer_indice([r for r in indices if r.name != ELEGIDOS])
        sueltos = {r.name: (r.name, *hora_de_audio(r, horas)) for r in audios if r.name not in en_chats}
        sin_chat = asignar_voces(list(sueltos.values()), avisados)
        # Fotos que copió la app: solo de los chats elegidos, y las que no vienen en un chat exportado
        en_chats = {m.archivo for m in completos if m.archivo}
        sueltas = [(r.name, *hora_de_audio(r, horas)) for r in imagenes if r.name not in en_chats]
        mas_fotos = asignar_fotos(sueltas, avisados, leer_elegidos([r for r in indices if r.name == ELEGIDOS]))
        todos = unir(avisados + mas_fotos, completos) + sin_chat
        voces = self.voces()
        self.pendientes = list(dict.fromkeys(
            m.audio for m in todos if m.audio in self._audios and m.audio not in voces))
        por_nombre = {r.name: r for r in imagenes + archivos}
        copiados = {m.archivo for m in todos
                    if m.archivo in por_nombre and self._copiar_archivo(por_nombre[m.archivo], m.app, m.chat)}
        carpetas = {m.archivo: _carpeta_chat(self.raiz, m.app, m.chat) / "archivos" / m.archivo
                     for m in todos if m.archivo in copiados}
        self._fotos = {n: r for n, r in carpetas.items() if Path(n).suffix.lower() in IMAGENES}
        descripciones = self.descripciones()
        self.fotos_pendientes = ([n for n in self._fotos if n not in descripciones]
                                 if self.describe_fotos else [])
        por_dia: dict[tuple, list[Mensaje]] = defaultdict(list)
        for m in sorted(todos, key=lambda m: m.momento):
            por_dia[(m.app, m.chat, m.momento.date())].append(m)
        cambiadas = []
        for (app, chat, dia), lista in por_dia.items():
            ruta = _ruta_nota(self.raiz, app, chat, dia)
            contenido = nota_del_dia(app, chat, dia, lista, voces, set(self.pendientes), copiados, descripciones)
            if not ruta.exists() or ruta.read_text(encoding="utf-8") != contenido:
                obsidian._escribir_si_cambia(ruta, contenido)
                cambiadas.append(ruta)
        self.estado_ruta.parent.mkdir(parents=True, exist_ok=True)
        self.estado_ruta.write_text(json.dumps(firma), encoding="utf-8")
        if cambiadas:
            log.info("Mensajes: %d nota(s) de chats actualizadas en %s", len(cambiadas), self.raiz)
        return cambiadas
