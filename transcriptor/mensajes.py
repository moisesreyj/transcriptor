"""Mensajes de WhatsApp y Teams en el segundo cerebro: una nota por chat y por día.

Llegan del celular por Syncthing, dentro de la carpeta de entrada:

- ``mensajes/AAAA-MM-DD.jsonl``: los que la app de Android vio en las notificaciones (solo los
  que llegan, no los que uno envía).
- ``whatsapp/*.txt`` o ``*.zip``: chats exportados desde WhatsApp ("Exportar chat"), con todo el
  historial, también lo que uno escribió.

Si un mensaje está en los dos, queda el del chat exportado. Las notas se rehacen cuando cambia
alguno de esos archivos.
"""
from __future__ import annotations

import json
import logging
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import obsidian

log = logging.getLogger("transcriptor")

PREFIJOS = ("chat de whatsapp con ", "whatsapp chat with ", "whatsapp chat - ", "conversa do whatsapp com ")
_INVISIBLES = dict.fromkeys(map(ord, "‎‏‪‬﻿"))
_ESPACIOS = {0x202F: " ", 0x00A0: " "}
# 8/12/26, 20:30 - Ana: hola      |  [8/12/26, 8:30:15 p. m.] Ana: hola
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
            res.append(Mensaje(app, chat, de.strip(), texto.strip(), momento, exportado=True))
    return res


# --------------------------------------------------------------------------- unir
def unir(notificados: list[Mensaje], exportados: list[Mensaje]) -> list[Mensaje]:
    """Todos los mensajes, sin repetir los que aparecen en la notificación y en el chat exportado."""
    claves = {m.clave() for m in exportados}
    vistos, res = set(), list(exportados)
    for m in notificados:
        exacta = (m.app, m.chat, m.de, m.momento, m.texto)
        if m.clave() in claves or exacta in vistos:
            continue
        vistos.add(exacta)
        res.append(m)
    return sorted(res, key=lambda m: m.momento)


def _ruta_nota(raiz: Path, app: str, chat: str, dia: date) -> Path:
    nombre = obsidian.nombre_valido(chat) or "Sin nombre"
    return raiz / obsidian.nombre_valido(app) / nombre / f"{nombre} {dia:%Y-%m-%d}.md"


def nota_del_dia(app: str, chat: str, dia: date, mensajes: list[Mensaje]) -> str:
    lineas = [
        "---",
        "tipo: mensajes",
        obsidian.GENERADO,
        f"app: {app}",
        f"chat: {json.dumps(chat, ensure_ascii=False)}",
        f"fecha: {dia:%Y-%m-%d}",
        *obsidian._yaml_lista("personas", [p.replace('"', "'") for p in sorted({m.de for m in mensajes})]),
        "---",
        f"# {chat} — {obsidian.dia_largo(dia)}",
        "",
    ]
    for m in mensajes:
        texto = m.texto.replace("\n", "\n  ")
        lineas.append(f"- **{m.momento:%H:%M}** {m.de}: {texto}")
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

    @property
    def activo(self) -> bool:
        return bool(self.cfg.get("activo", True) and self.raiz)

    def fuentes(self) -> tuple[list[Path], list[Path]]:
        """Archivos de notificaciones y chats exportados que llegaron del celular."""
        notificaciones, exportados = [], []
        if not self.origen.is_dir():
            return notificaciones, exportados
        for ruta in self.origen.rglob("*"):
            partes = ruta.relative_to(self.origen).parts
            if any(p.startswith(".") or p.startswith("~syncthing~") for p in partes) or not ruta.is_file():
                continue
            carpeta, ext = ruta.parent.name.lower(), ruta.suffix.lower()
            if carpeta == "mensajes" and ext == ".jsonl":
                notificaciones.append(ruta)
            elif carpeta == "whatsapp" and ext in (".txt", ".zip"):
                exportados.append(ruta)
        return sorted(notificaciones), sorted(exportados)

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
        notificaciones, exportados = self.fuentes()
        firma = self._firma(notificaciones + exportados)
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
        por_dia: dict[tuple, list[Mensaje]] = defaultdict(list)
        for m in unir(avisados, completos):
            por_dia[(m.app, m.chat, m.momento.date())].append(m)
        cambiadas = []
        for (app, chat, dia), lista in por_dia.items():
            ruta = _ruta_nota(self.raiz, app, chat, dia)
            contenido = nota_del_dia(app, chat, dia, lista)
            if not ruta.exists() or ruta.read_text(encoding="utf-8") != contenido:
                obsidian._escribir_si_cambia(ruta, contenido)
                cambiadas.append(ruta)
        self.estado_ruta.parent.mkdir(parents=True, exist_ok=True)
        self.estado_ruta.write_text(json.dumps(firma), encoding="utf-8")
        if cambiadas:
            log.info("Mensajes: %d nota(s) de chats actualizadas en %s", len(cambiadas), self.raiz)
        return cambiadas
