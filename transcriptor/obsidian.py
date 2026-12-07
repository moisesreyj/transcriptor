"""Segundo cerebro: cada grabación se vuelve una nota de Obsidian enlazada a personas y temas.

La bóveda es una carpeta normal con archivos .md; ábrela en Obsidian con "Abrir carpeta como bóveda".
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from . import salida
from .resumir import _mmss
from .transcribir import Transcripcion

MIS_NOTAS = "## Mis notas"
_INVALIDOS = re.compile(r'[\\/:*?"<>|#^\[\]]')
_VACIOS = {"", "ninguna", "ninguno", "n/a", "no aplica", "-"}


def nombre_valido(texto: str) -> str:
    """Nombre usable como archivo y como enlace [[...]] de Obsidian."""
    return re.sub(r"\s+", " ", _INVALIDOS.sub("", texto)).strip(" .")[:120]


def _items(valor: str) -> list[str]:
    partes = valor.split(";") if ";" in valor else valor.split(",")
    res = []
    for p in partes:
        limpio = nombre_valido(p.replace("[[", "").replace("]]", "").strip(" '*_`"))
        if limpio.lower() not in _VACIOS and not re.fullmatch(r"HABLANTE_\d+", limpio):
            res.append(limpio)
    return res


def _unicos(nombres: list[str]) -> list[str]:
    vistos, res = set(), []
    for n in nombres:
        if n and n.lower() not in vistos:
            vistos.add(n.lower())
            res.append(n)
    return res


def extraer_etiquetas(markdown: str) -> tuple[str, list[str], list[str]]:
    """Quita la sección "## Etiquetas" del resumen y devuelve (resto, personas, temas)."""
    m = re.search(r"^## Etiquetas[ \t]*\n(.*?)(?=^## |\Z)", markdown, re.S | re.M)
    if not m:
        return markdown, [], []
    personas, temas = [], []
    for linea in m.group(1).splitlines():
        clave, _, valor = linea.partition(":")
        clave = clave.strip(" -*").lower()
        if clave.startswith("persona"):
            personas += _items(valor)
        elif clave.startswith("tema"):
            temas += _items(valor)
    resto = (markdown[: m.start()] + markdown[m.end():]).rstrip() + "\n"
    return resto, _unicos(personas), _unicos(temas)


def enlazar(markdown: str, nombres: list[str]) -> str:
    """Convierte en [[enlace]] la primera mención de cada nombre (fuera de títulos y bloques de código)."""
    nombres = sorted(_unicos(nombres), key=len, reverse=True)
    if not nombres:
        return markdown
    canon = {n.lower(): n for n in nombres}
    patron = re.compile(r"(?<![\w\[|])(" + "|".join(re.escape(n) for n in nombres) + r")(?![\w\]])", re.I)
    enlazados: set[str] = set()

    def reemplazar(m: re.Match) -> str:
        clave = m.group(1).lower()
        if clave in enlazados:
            return m.group(0)
        enlazados.add(clave)
        destino = canon[clave]
        return f"[[{destino}]]" if m.group(1) == destino else f"[[{destino}|{m.group(1)}]]"

    lineas, en_codigo = [], False
    for linea in markdown.split("\n"):
        if linea.lstrip().startswith("```"):
            en_codigo = not en_codigo
        elif not en_codigo and not linea.startswith("#"):
            linea = patron.sub(reemplazar, linea)
        lineas.append(linea)
    return "\n".join(lineas)


def _fecha(carpeta: Path) -> datetime:
    try:
        return datetime.strptime(carpeta.name[:15], "%Y-%m-%d_%H%M")
    except ValueError:
        return datetime.fromtimestamp(carpeta.stat().st_mtime)


def _yaml_lista(clave: str, valores: list[str]) -> list[str]:
    if not valores:
        return [f"{clave}: []"]
    return [f"{clave}:"] + [f'  - "{v}"' for v in valores]


class Boveda:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.raiz = Path(cfg["boveda"]).expanduser()
        self.notas = self.raiz / cfg["carpeta_notas"]
        self.personas = self.raiz / cfg["carpeta_personas"]
        self.temas = self.raiz / cfg["carpeta_temas"]

    @staticmethod
    def _existentes(carpeta: Path) -> list[str]:
        return sorted(p.stem for p in carpeta.glob("*.md")) if carpeta.is_dir() else []

    def pista(self, personas_conocidas: list[str] = ()) -> str:
        """Texto para el modelo: nombres que ya existen, para que los reutilice tal cual."""
        temas = self._existentes(self.temas)[:200]
        personas = _unicos(self._existentes(self.personas) + list(personas_conocidas))[:200]
        partes = []
        if temas:
            partes.append("Temas que ya existen en el segundo cerebro (si alguno aplica, usa el nombre exacto): "
                          + "; ".join(temas))
        if personas:
            partes.append("Personas que ya existen (si es la misma persona, usa el nombre exacto): "
                          + "; ".join(personas))
        return "\n".join(partes)

    def _crear_ficha(self, carpeta: Path, nombre: str, tipo: str) -> None:
        ruta = carpeta / f"{nombre}.md"
        if ruta.exists():
            return  # nunca se sobrescribe: es del usuario
        carpeta.mkdir(parents=True, exist_ok=True)
        ruta.write_text(
            f"---\ntipo: {tipo}\n---\n# {nombre}\n\n"
            "Las grabaciones relacionadas aparecen en el panel **Enlaces entrantes** (backlinks).\n",
            encoding="utf-8",
        )

    def escribir(self, carpeta: Path, markdown: str, t: Transcripcion | None, origen: str = "") -> Path:
        """Crea o actualiza la nota de la grabación de `carpeta` (carpeta de salida). Devuelve su ruta."""
        carpeta = Path(carpeta)
        cuerpo, personas, temas = extraer_etiquetas(markdown)
        if t is not None:
            personas = _unicos(personas + [n for n in (t.hablantes or {}).values() if n])
        personas = [nombre_valido(p) for p in personas if nombre_valido(p)]
        temas = [nombre_valido(x) for x in temas if nombre_valido(x)]

        fecha = _fecha(carpeta)
        titulo = next((l[2:].strip() for l in cuerpo.splitlines() if l.startswith("# ")), carpeta.name)
        nombre = nombre_valido(f"{fecha:%Y-%m-%d %H%M} {titulo}")

        # Dónde quedó la nota la vez anterior (el título puede cambiar al regenerar el resumen)
        registro = carpeta / "obsidian.json"
        anterior = None
        if registro.exists():
            previo_reg = json.loads(registro.read_text(encoding="utf-8"))
            anterior = self.raiz / previo_reg["nota"]
            origen = origen or previo_reg.get("origen", "")
        ruta = self.notas / f"{nombre}.md"
        n = 2
        while ruta.exists() and ruta != anterior:
            ruta = self.notas / f"{nombre} ({n}).md"
            n += 1

        mis_notas = ""
        if anterior and anterior.exists():
            previo = anterior.read_text(encoding="utf-8")
            if f"\n{MIS_NOTAS}\n" in previo:
                mis_notas = previo.split(f"\n{MIS_NOTAS}\n", 1)[1].strip()

        props = ["---", "tipo: grabación", f"fecha: {fecha:%Y-%m-%dT%H:%M}"]
        if t is not None:
            props.append(f'duracion: "{_mmss(t.duracion)}"')
        props += _yaml_lista("personas", [f"[[{p}]]" for p in personas])
        props += _yaml_lista("temas", [f"[[{x}]]" for x in temas])
        if origen:
            props.append(f'origen: "{origen}"')
        props += [f'archivos: "{carpeta.as_posix()}"', "tags:", "  - grabacion", "---"]

        partes = ["\n".join(props), enlazar(cuerpo.strip(), personas + temas)]
        if t is not None and t.segmentos and self.cfg.get("incluir_transcripcion", True):
            cita = "\n".join(f"> {l}" if l else ">" for l in salida.a_texto(t).strip().splitlines())
            partes.append(f"## Transcripción\n\n> [!quote]- Transcripción completa\n{cita}")
        partes.append(f"{MIS_NOTAS}\n\n{mis_notas}".rstrip())

        self.notas.mkdir(parents=True, exist_ok=True)
        ruta.write_text("\n\n".join(partes) + "\n", encoding="utf-8")
        if anterior and anterior.exists() and anterior != ruta:
            anterior.unlink()
        registro.write_text(
            json.dumps({"nota": ruta.relative_to(self.raiz).as_posix(), "origen": origen}, ensure_ascii=False), encoding="utf-8"
        )

        for p in personas:
            self._crear_ficha(self.personas, p, "persona")
        for x in temas:
            self._crear_ficha(self.temas, x, "tema")
        return ruta
