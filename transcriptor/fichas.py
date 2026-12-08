"""Fichas de personas que se escriben solas.

Cada persona de `Personas/` recibe una ficha con quién es, de qué han hablado, lo último que se
habló, sus pendientes y sus grabaciones. Se rehace cuando aparece en una grabación nueva; lo que
el usuario escriba en "## Mis notas" se conserva.
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import unicodedata
from datetime import datetime

from . import obsidian
from .resumir import chat
from .semanal import _lista, _sin_transcripcion

log = logging.getLogger("transcriptor")
_cerrojo = threading.Lock()
MAX_NOTAS = 30          # grabaciones más recientes que lee el modelo
MAX_TEXTO = 150_000

SISTEMA = """Eres el segundo cerebro de una persona (el dueño de las grabaciones). Te doy las notas \
de las grabaciones donde aparece otra persona (o el propio dueño): resúmenes, decisiones y tareas, \
de la más reciente a la más antigua. Escribe la ficha de esa persona en español, clara y breve \
(se lee en el celular). Hoy es {hoy}.

Responde SOLO en Markdown con esta estructura exacta:

## En pocas palabras
De 1 a 3 frases: quién es para el dueño (relación, rol) según lo que se ve en las notas, y qué \
papel tiene en sus conversaciones. Si no se sabe, dilo sin inventar.

## De qué han hablado
De 2 a 8 viñetas agrupando por tema lo que esta persona dijo, propuso o le pasa, de lo más a lo \
menos importante. Al final de cada viñeta, el enlace a la nota: [[nombre exacto de la nota]].

## Lo último
Una o dos frases sobre la conversación más reciente: fecha y de qué se trató, con su enlace.

No uses casillas "- [ ]" (las tareas se listan aparte) ni títulos de nivel 1 o 3. No inventes."""


def _clave(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()


def menciona(texto: str, nombre: str) -> bool:
    """True si el texto nombra a la persona (sin importar tildes ni mayúsculas)."""
    return re.search(rf"(?<!\w){re.escape(_clave(nombre))}(?!\w)", _clave(texto)) is not None


def notas_de(nombre: str, notas: list[dict]) -> list[dict]:
    """Grabaciones donde aparece la persona (propiedad "personas"), de la más reciente a la más antigua."""
    return [n for n in notas if nombre in _lista(n["texto"], "personas")]


def bloque_pendientes(nombre: str, notas: list[dict]) -> str:
    """Tareas abiertas que mencionan a la persona (con el formato que entiende la sincronización)."""
    bloques = []
    for n in notas:
        tareas = [x for ok, x in n["tareas"] if not ok and menciona(x, nombre)]
        if tareas:
            bloques.append(f"### [[{n['nombre']}|{n['fecha']:%Y-%m-%d} · {n['titulo']}]]\n"
                           + "\n".join(f"- [ ] {x}" for x in tareas))
    return f"## Pendientes con {nombre}\n\n" + ("\n\n".join(bloques) if bloques else "Ninguno.")


def huella(notas: list[dict]) -> str:
    return hashlib.sha1("|".join(sorted(n["nombre"] for n in notas)).encode()).hexdigest()[:12]


def es_generada(texto: str) -> bool:
    return obsidian.GENERADO in texto


class Fichas:
    def __init__(self, procesador):
        self.p = procesador
        self.bov = procesador.boveda()

    def _huella_guardada(self, ruta) -> str | None:
        if not ruta.exists():
            return None
        m = re.search(r"^huella: (\w+)", ruta.read_text(encoding="utf-8"), re.M)
        return m.group(1) if m else ""

    def revisar(self) -> list[str]:
        """Rehace las fichas de las personas que aparecieron en grabaciones nuevas."""
        if not self.bov or not self.bov.personas.is_dir():
            return []
        hechas = []
        with _cerrojo:
            todas = self.bov._leer_notas()
            for ruta in sorted(self.bov.personas.glob("*.md")):
                notas = notas_de(ruta.stem, todas)
                if notas and self._huella_guardada(ruta) != huella(notas):
                    try:
                        self.escribir(ruta.stem, notas)
                        hechas.append(ruta.stem)
                    except Exception:
                        log.exception("No se pudo escribir la ficha de %s", ruta.stem)
        return hechas

    def generar(self, nombre: str):
        """Rehace ya la ficha de una persona."""
        if not self.bov:
            return None
        with _cerrojo:
            notas = notas_de(nombre, self.bov._leer_notas())
            return self.escribir(nombre, notas) if notas else None

    def escribir(self, nombre: str, notas: list[dict]):
        log.info("Ficha de %s (%d grabaciones) ...", nombre, len(notas))
        ruta = self.bov.personas / f"{nombre}.md"
        bloques, total = [], 0
        for n in notas[:MAX_NOTAS]:
            texto = _sin_transcripcion(n["texto"])
            if total + len(texto) > MAX_TEXTO:
                break
            total += len(texto)
            bloques.append(f'<nota nombre="{n["nombre"]}">\n{texto}\n</nota>')
        cuerpo = chat(self.p.config["resumen"], SISTEMA.format(hoy=datetime.now().strftime("%Y-%m-%d")),
                      f"Persona: {nombre}\n\n" + "\n\n".join(bloques), self.p.cliente_claude, 3000, "low")
        cuerpo = re.sub(r"^#{1}\s.*\n?", "", cuerpo.strip(), flags=re.M)
        cuerpo = re.sub(r"^###+\s*(.+)$", r"**\1**", cuerpo, flags=re.M)
        cuerpo = re.sub(r"^(\s*[-*]) \[[ xX]\] ", r"\1 ", cuerpo, flags=re.M)

        # Lo que el usuario escribió antes: la ficha vacía que creó la app no cuenta
        mis_notas = ""
        if ruta.exists():
            previo = ruta.read_text(encoding="utf-8")
            if previo != self.bov._ficha(nombre, "persona"):
                mis_notas = obsidian.mis_notas_de(ruta)

        temas = sorted({x for n in notas for x in _lista(n["texto"], "temas")})
        partes = [
            "\n".join(["---", "tipo: persona", f"grabaciones: {len(notas)}",
                       f"ultima: {notas[0]['fecha']:%Y-%m-%d}", f"huella: {huella(notas)}", obsidian.GENERADO,
                       *obsidian._yaml_lista("temas", [f"[[{x}]]" for x in temas]),
                       "tags:", "  - persona", "---"]) + f"\n# {nombre}",
            cuerpo,
            bloque_pendientes(nombre, notas),
            "## Grabaciones\n\n" + "\n".join(
                f"- {n['fecha']:%Y-%m-%d %H:%M} [[{n['nombre']}|{n['titulo']}]]" for n in notas),
            f"{obsidian.MIS_NOTAS}\n\n{mis_notas}".rstrip(),
        ]
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text("\n\n".join(partes) + "\n", encoding="utf-8")
        return ruta
