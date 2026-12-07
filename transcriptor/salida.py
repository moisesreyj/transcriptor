"""Escritura de archivos de salida: .txt, .srt, .json, resumen.md y mapa.html."""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from .transcribir import Transcripcion


def _tiempo_srt(seg: float) -> str:
    ms = int(round(seg * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def a_srt(t: Transcripcion) -> str:
    bloques = []
    for i, s in enumerate(t.segmentos, 1):
        quien = t.nombre(s)
        texto = f"[{quien}] {s.texto}" if quien else s.texto
        bloques.append(f"{i}\n{_tiempo_srt(s.inicio)} --> {_tiempo_srt(s.fin)}\n{texto}\n")
    return "\n".join(bloques)


def a_texto(t: Transcripcion) -> str:
    """Texto plano; con hablantes, un párrafo por intervención: 'Juan [01:23]: ...'."""
    if not t.tiene_hablantes:
        return t.texto + "\n"
    from .resumir import _mmss

    parrafos, actual, quien, inicio = [], [], None, 0.0
    for s in t.segmentos:
        nombre = t.nombre(s) or "?"
        if nombre != quien and actual:
            parrafos.append(f"{quien} [{_mmss(inicio)}]: {' '.join(actual)}")
            actual = []
        if not actual:
            quien, inicio = nombre, s.inicio
        actual.append(s.texto.strip())
    if actual:
        parrafos.append(f"{quien} [{_mmss(inicio)}]: {' '.join(actual)}")
    return "\n\n".join(parrafos) + "\n"


def guardar_transcripcion(t: Transcripcion, carpeta: Path) -> None:
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / "transcripcion.json").write_text(json.dumps(t.a_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    (carpeta / "transcripcion.txt").write_text(a_texto(t), encoding="utf-8")
    (carpeta / "transcripcion.srt").write_text(a_srt(t), encoding="utf-8")


def cargar_transcripcion(carpeta: Path) -> Transcripcion | None:
    ruta = carpeta / "transcripcion.json"
    if ruta.exists():
        return Transcripcion.desde_dict(json.loads(ruta.read_text(encoding="utf-8")))
    return None


def extraer_mermaid(markdown: str) -> str | None:
    m = re.search(r"```mermaid\s*\n(.*?)```", markdown, re.S)
    return m.group(1).strip() if m else None


PLANTILLA_HTML = """<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<title>{titulo}</title>
<style>
 body {{ font-family: system-ui, sans-serif; margin: 2rem; background: #fafafa; }}
 h1 {{ font-size: 1.4rem; }}
 .mermaid {{ background: #fff; border-radius: 12px; padding: 1rem; box-shadow: 0 1px 4px #0002; }}
</style></head>
<body>
<h1>{titulo}</h1>
<pre class="mermaid">
{diagrama}
</pre>
<script type="module">
 import mermaid from "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs";
 mermaid.initialize({{ startOnLoad: true, theme: "default" }});
</script>
</body></html>
"""


def guardar_resumen(markdown: str, carpeta: Path) -> None:
    (carpeta / "resumen.md").write_text(markdown + "\n", encoding="utf-8")
    diagrama = extraer_mermaid(markdown)
    if diagrama:
        titulo = next((l[2:].strip() for l in markdown.splitlines() if l.startswith("# ")), "Mapa conceptual")
        (carpeta / "mapa.html").write_text(
            PLANTILLA_HTML.format(titulo=html.escape(titulo), diagrama=html.escape(diagrama)),
            encoding="utf-8",
        )
