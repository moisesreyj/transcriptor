"""Notas que envía el PC del trabajo: una bitácora por día, el estado actual y un informe por mes.

El otro PC solo elige el tipo de nota y su contenido. El nombre del archivo, la carpeta y las
propiedades los pone este módulo, así que no puede tocar ninguna otra nota de la bóveda.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from . import obsidian

MAX_LETRAS = 30_000
MAX_DIAS = 31  # hasta cuándo se acepta un envío atrasado
TIPOS = {
    "bitacora": ("{f:%Y-%m-%d} Bitácora de trabajo", "Bitácora de trabajo"),
    "estado": (obsidian.ESTADO_TRABAJO, obsidian.ESTADO_TRABAJO),
    "informe": ("{f:%Y-%m} Informe de trabajo", "Informe de trabajo"),
}
_CASILLA = re.compile(r"^(\s*[-*]) (?:\[[ xX]\]\s*)+", re.M)
# Red de seguridad para lo evidente; lo demás lo cuida la skill del otro PC
_SECRETOS = {
    "una clave privada": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "una clave o un token": re.compile(
        r"\b(sk-[\w-]{20,}|gh[pousr]_\w{30,}|github_pat_\w{30,}|AKIA[0-9A-Z]{16}|AIza[\w-]{30,}|xox[abprs]-[\w-]{10,}"
        r"|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]+|[Bb]earer\s+[\w.~+/-]{20,})"),
    "una contraseña": re.compile(
        r"(?i)\b(password|passwd|pwd|contraseña|clave|secret|secreto|token|api[ _-]?key|accountkey|sharedaccesskey)\b"
        r"[\"'`*]*\s*[:=]\s*[\"'`*]*(?=[^\s\"'`]*\d)(?=[^\s\"'`]*[A-Za-z])[^\s\"'`]{8,}"),
    "una dirección con usuario y contraseña": re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@", re.I),
}


def _revisar_secretos(texto: str) -> None:
    for i, linea in enumerate(texto.split("\n"), 1):
        for que, patron in _SECRETOS.items():
            if patron.search(linea):  # el mensaje no repite el valor
                raise ValueError(f"No se guardó: la línea {i} parece tener {que}. Quítala y vuelve a enviar")


def _fecha_guardada(texto: str) -> date | None:
    m = re.search(r"^fecha: (\d{4}-\d{2}-\d{2})", texto, re.M)
    return date.fromisoformat(m.group(1)) if m else None


def guardar(bov: obsidian.Boveda, tipo: str, contenido: str, fecha: str = "", temas: list[str] = (),
            ahora: datetime | None = None) -> dict:
    """Crea o reemplaza la nota de ese tipo. Conserva "Mis notas" y las tareas que ya estaban hechas."""
    if tipo not in TIPOS:
        raise ValueError(f"tipo debe ser uno de: {', '.join(TIPOS)}")
    ahora = ahora or datetime.now()
    try:
        dia = date.fromisoformat(fecha) if fecha else ahora.date()
    except ValueError:
        raise ValueError("fecha debe ser AAAA-MM-DD") from None
    if not ahora.date() - timedelta(days=MAX_DIAS) <= dia <= ahora.date():
        raise ValueError(f"fecha debe estar entre hoy y hace {MAX_DIAS} días")

    texto = obsidian._FRONTMATTER.sub("", contenido.replace("\r\n", "\n").strip() + "\n")
    if len(texto) > MAX_LETRAS:
        raise ValueError(f"No se guardó: tiene {len(texto)} letras y el máximo es {MAX_LETRAS}. Resúmelo")
    _revisar_secretos(texto)
    texto = re.split(rf"^{obsidian.MIS_NOTAS}[ \t]*$", texto, maxsplit=1, flags=re.M)[0]  # esa sección es del usuario
    texto = re.sub(r"\A\s*# .*\n", "", texto).strip()
    if not texto:
        raise ValueError("No se guardó: el contenido está vacío")
    if tipo != "estado":  # las tareas viven solo en el estado: si no, saldrían repetidas en Pendientes
        texto = _CASILLA.sub(r"\1 ", texto)

    nombre, titulo = TIPOS[tipo]
    ruta = bov.trabajo / f"{nombre.format(f=dia)}.md"
    previo = ruta.read_text(encoding="utf-8") if ruta.exists() else ""
    guardada = _fecha_guardada(previo)
    if guardada and guardada > dia:
        raise ValueError(f"No se guardó: ya hay una versión más reciente ({guardada})")
    hechas = {x for ok, x in obsidian.tareas_de(previo) if ok}
    if bov.pendientes.exists():  # marcadas hace un momento, que aún no pasan a su nota
        hechas |= {x for n, x in obsidian.marcadas_en_indice(bov.pendientes.read_text(encoding="utf-8"))
                   if n == ruta.stem}
    texto = obsidian.marcar_hechas(texto, hechas)

    momento = ahora if dia == ahora.date() else datetime.combine(dia, time(18))
    props = ["---", "tipo: trabajo", f"fecha: {momento:%Y-%m-%dT%H:%M}", f'clase: "{obsidian.TRABAJO}"',
             *obsidian._yaml_lista("temas", [f"[[{t}]]" for t in temas]),
             'origen: "PC del trabajo"', "tags:", "  - trabajo", "---"]
    mias = obsidian.mis_notas_de(ruta)
    final = "\n".join(props) + f"\n# {titulo}\n\n{texto}\n\n" + f"{obsidian.MIS_NOTAS}\n\n{mias}".rstrip() + "\n"
    obsidian._escribir_si_cambia(ruta, final)
    return {"guardada": ruta.stem, "reemplazo": bool(previo),
            "tareas_abiertas": sum(not ok for ok, _ in obsidian.tareas_de(texto))}
