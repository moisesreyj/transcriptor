"""Chats de Teams del trabajo, guardados por el flujo de Power Automate "Segundo cerebro - Chats de Teams".

El flujo crea un archivo JSON por mensaje en ``OneDrive del trabajo/SegundoCerebro/Teams``: el
mensaje como lo da Teams ("Obtener detalles del mensaje") más ``conversationId``. OneDrive lo
sincroniza al PC y aquí se convierte en mensajes, que van a las mismas notas que los de WhatsApp
(``Mensajes/Teams/<chat>/``). Trae también lo que uno escribe.

Teams no da el nombre del chat. Se toma del aviso que vio el celular para el mismo mensaje (los
grupos tienen nombre ahí); si no hay, se usan los nombres de quienes escriben, sin uno mismo.
"""
from __future__ import annotations

import html
import json
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

from .mensajes import AVISO_BOT, Mensaje

log = logging.getLogger("transcriptor")

APP = "Teams"


def carpeta_por_defecto() -> Path | None:
    """``SegundoCerebro/Teams`` en el OneDrive del trabajo ("OneDrive - <empresa>")."""
    for base in sorted(Path.home().glob("OneDrive - *")):
        carpeta = base / "SegundoCerebro" / "Teams"
        if carpeta.is_dir():
            return carpeta
    return None


# --------------------------------------------------------------------------- texto
class _Texto(HTMLParser):
    _SALTOS = {"br", "p", "div", "li", "tr", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.partes: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "emoji" or tag == "img":
            alt = dict(attrs).get("alt")
            if alt:
                self.partes.append(alt)
        elif tag in self._SALTOS:
            self.partes.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SALTOS:
            self.partes.append("\n")

    def handle_data(self, data):
        self.partes.append(data)


def texto_de(cuerpo: dict | None) -> str:
    """El texto de un mensaje de Teams, sin HTML."""
    cuerpo = cuerpo or {}
    contenido = cuerpo.get("content") or ""
    if (cuerpo.get("contentType") or "").lower() == "html":
        p = _Texto()
        p.feed(contenido)
        p.close()
        contenido = "".join(p.partes)
    else:
        contenido = html.unescape(contenido)
    contenido = contenido.replace("\xa0", " ")
    lineas = [" ".join(linea.split()) for linea in contenido.splitlines()]
    return re.sub(r"\n{2,}", "\n", "\n".join(l for l in lineas if l)).strip()


def _quien(d: dict) -> str:
    de = d.get("from") or {}
    for clave in ("user", "application", "device"):
        nombre = ((de.get(clave) or {}).get("displayName") or "").strip()
        if nombre:
            return nombre
    return ""


def _momento(valor: str) -> datetime:
    """``2026-12-09T14:24:47.12Z`` (UTC) → hora local, sin zona."""
    v = valor.strip().replace("Z", "+00:00")
    # fromisoformat solo acepta 3 o 6 decimales en algunos casos: se normaliza a 6
    v = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], v)
    return datetime.fromisoformat(v).astimezone().replace(tzinfo=None)


def leer_archivo(ruta: Path) -> tuple[str, Mensaje] | None:
    """(id del chat, mensaje) de un archivo del flujo, o None si no es un mensaje que guardar."""
    try:
        d = json.loads(ruta.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        log.debug("Teams: no se pudo leer %s: %s", ruta.name, e)
        return None
    if not isinstance(d, dict) or "value" in d and "body" not in d:
        return None  # archivos del flujo viejo: solo traían el aviso, sin el mensaje
    if (d.get("messageType") or "message") != "message" or d.get("deletedDateTime"):
        return None
    chat = d.get("conversationId") or d.get("chatId") or ""
    if not chat or not d.get("createdDateTime"):
        return None
    texto = texto_de(d.get("body"))
    if AVISO_BOT.search(texto):
        return None  # "Juan added read.ai meeting notes to the meeting...": aviso automático
    adjuntos = [a.get("name") for a in d.get("attachments") or [] if a.get("name")]
    texto = "\n".join([texto] * bool(texto) + [f"📎 {n}" for n in adjuntos])
    if not texto:
        return None
    try:
        momento = _momento(d["createdDateTime"])
    except ValueError:
        return None
    return chat, Mensaje(APP, chat, _quien(d), texto, momento, exportado=True)


# --------------------------------------------------------------------------- nombres
def _yo(por_chat: dict[str, list[Mensaje]], yo: str) -> str:
    """Uno mismo: el de la configuración, o quien escribe en más chats."""
    if yo:
        return yo
    cuenta = Counter(p for lista in por_chat.values() for p in {m.de for m in lista if m.de})
    if len(por_chat) >= 2 and cuenta:
        nombre, veces = cuenta.most_common(1)[0]
        if veces >= 2:
            return nombre
    return ""


def _clave(m: Mensaje) -> tuple:
    return m.momento.replace(second=0, microsecond=0), " ".join(m.texto.split())


def nombrar(mensajes: list[tuple[str, Mensaje]], avisados: list[Mensaje], yo: str = "",
            nombres: dict[str, str] | None = None) -> list[Mensaje]:
    """Pone a cada mensaje el nombre de su chat.

    ``avisados``: mensajes de Teams que vio el celular (traen el nombre del chat).
    ``nombres``: nombres ya conocidos por id de chat; se completa con los nuevos.
    """
    nombres = nombres if nombres is not None else {}
    por_chat: dict[str, list[Mensaje]] = defaultdict(list)
    for chat, m in mensajes:
        por_chat[chat].append(m)
    vistos = {_clave(a): a.chat for a in avisados if a.app == APP}
    for chat, lista in por_chat.items():
        if chat in nombres:
            continue
        for m in lista:
            if _clave(m) in vistos:
                nombres[chat] = vistos[_clave(m)]
                break
    yo = _yo(por_chat, yo)
    res = []
    for chat, lista in por_chat.items():
        nombre = nombres.get(chat)
        if not nombre:
            otros = list(dict.fromkeys(m.de for m in sorted(lista, key=lambda m: m.momento)
                                       if m.de and m.de != yo))
            nombre = ", ".join(otros[:3]) + (" y otros" if len(otros) > 3 else "") if otros else (
                "Reunión" if "meeting_" in chat else "Chat") + f" {chat.split(':')[-1][:8]}"
        for m in lista:
            m.chat = nombre
            res.append(m)
    return res


def leer_carpeta(carpeta: Path | None) -> tuple[list[Path], list[tuple[str, Mensaje]]]:
    """Archivos del flujo y sus mensajes."""
    if not carpeta or not carpeta.is_dir():
        return [], []
    rutas = sorted(carpeta.glob("*.json"))
    leidos = [x for x in map(leer_archivo, rutas) if x]
    return rutas, leidos
