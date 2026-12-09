"""Fichas de personas y de temas que se escriben solas.

Cada persona de `Personas/` recibe una ficha con quién es, de qué han hablado, lo último que se
habló, sus pendientes y sus grabaciones. Cada tema de `Temas/` que sale en dos o más grabaciones
recibe una ficha con cómo ha ido, lo decidido y lo que sigue abierto. Se rehacen cuando aparecen
en una grabación nueva; lo que el usuario escriba en "## Mis notas" se conserva.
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

SISTEMA_TEMA = """Eres el segundo cerebro de una persona (el dueño de las grabaciones). Te doy las \
notas de las grabaciones sobre un tema: resúmenes, decisiones y tareas, de la más reciente a la \
más antigua. Escribe la ficha del tema en español, clara y breve (se lee en el celular). Hoy es {hoy}.

Responde SOLO en Markdown con esta estructura exacta:

## En pocas palabras
De 2 a 4 frases: de qué se trata el tema y en qué estado está hoy.

## Cómo ha ido
Una viñeta por momento importante, de la más antigua a la más reciente, para que se vea cómo ha \
cambiado: "**fecha**: qué pasó, qué se dijo o qué cambió [[nombre exacto de la nota]]".

## Decisiones
Viñetas con lo que se decidió y su enlace. Escribe "Ninguna" si no hubo.

## Preguntas abiertas
Viñetas con lo que sigue sin resolverse. Escribe "Ninguna" si no hay.

No uses casillas "- [ ]" (las tareas se listan aparte) ni títulos de nivel 1 o 3. No inventes."""

# Lo que cambia entre fichas de personas y de temas
TIPOS = {
    "persona": {"propiedad": "personas", "otra": "temas", "sistema": SISTEMA, "minimo": 1,
                "pendientes": "## Pendientes con "},
    "tema": {"propiedad": "temas", "otra": "personas", "sistema": SISTEMA_TEMA, "minimo": 2,
             "pendientes": "## Pendientes del tema"},
}


def _clave(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()


def menciona(texto: str, nombre: str) -> bool:
    """True si el texto nombra a la persona (sin importar tildes ni mayúsculas)."""
    return re.search(rf"(?<!\w){re.escape(_clave(nombre))}(?!\w)", _clave(texto)) is not None


def notas_de(nombre: str, notas: list[dict], tipo: str = "persona") -> list[dict]:
    """Grabaciones con esa persona o tema (en sus propiedades), de la más reciente a la más antigua."""
    return [n for n in notas if nombre in _lista(n["texto"], TIPOS[tipo]["propiedad"])]


def bloque_pendientes(nombre: str, notas: list[dict], tipo: str = "persona") -> str:
    """Tareas abiertas (con el formato que entiende la sincronización): las que mencionan a la
    persona, o todas las de las grabaciones del tema."""
    bloques = []
    for n in notas:
        tareas = [x for ok, x in n["tareas"] if not ok and (tipo == "tema" or menciona(x, nombre))]
        if tareas:
            bloques.append(f"### [[{n['nombre']}|{n['fecha']:%Y-%m-%d} · {n['titulo']}]]\n"
                           + "\n".join(f"- [ ] {x}" for x in tareas))
    titulo = f"## Pendientes con {nombre}" if tipo == "persona" else TIPOS[tipo]["pendientes"]
    return f"{titulo}\n\n" + ("\n\n".join(bloques) if bloques else "Ninguno.")


def huella(notas: list[dict]) -> str:
    return hashlib.sha1("|".join(sorted(n["nombre"] for n in notas)).encode()).hexdigest()[:12]


def es_generada(texto: str) -> bool:
    return obsidian.GENERADO in texto


class Fichas:
    def __init__(self, procesador, tipo: str = "persona"):
        self.p = procesador
        self.tipo = tipo
        self.t = TIPOS[tipo]
        self.bov = procesador.boveda()
        self.carpeta = (self.bov.personas if tipo == "persona" else self.bov.temas) if self.bov else None

    def _huella_guardada(self, ruta) -> str | None:
        if not ruta.exists():
            return None
        m = re.search(r"^huella: (\w+)", ruta.read_text(encoding="utf-8"), re.M)
        return m.group(1) if m else ""

    def revisar(self) -> list[str]:
        """Rehace las fichas de las personas (o temas) que aparecieron en grabaciones nuevas."""
        if not self.bov or not self.carpeta.is_dir():
            return []
        hechas = []
        with _cerrojo:
            todas = self.bov._leer_notas()
            for ruta in sorted(self.carpeta.glob("*.md")):
                notas = notas_de(ruta.stem, todas, self.tipo)
                if len(notas) >= self.t["minimo"] and self._huella_guardada(ruta) != huella(notas):
                    try:
                        self.escribir(ruta.stem, notas)
                        hechas.append(ruta.stem)
                    except Exception:
                        log.exception("No se pudo escribir la ficha de %s", ruta.stem)
        return hechas

    def generar(self, nombre: str):
        """Rehace ya la ficha de una persona o tema."""
        if not self.bov:
            return None
        with _cerrojo:
            notas = notas_de(nombre, self.bov._leer_notas(), self.tipo)
            return self.escribir(nombre, notas) if notas else None

    def escribir(self, nombre: str, notas: list[dict]):
        log.info("Ficha de %s (%d grabaciones) ...", nombre, len(notas))
        ruta = self.carpeta / f"{nombre}.md"
        bloques, total = [], 0
        for n in notas[:MAX_NOTAS]:
            texto = _sin_transcripcion(n["texto"])
            if total + len(texto) > MAX_TEXTO:
                break
            total += len(texto)
            bloques.append(f'<nota nombre="{n["nombre"]}">\n{texto}\n</nota>')
        sistema = self.t["sistema"].format(hoy=datetime.now().strftime("%Y-%m-%d"))
        cuerpo = chat(self.p.config["resumen"], sistema,
                      f"{self.tipo.capitalize()}: {nombre}\n\n" + "\n\n".join(bloques), self.p.cliente_claude,
                      3000, "low")
        cuerpo = re.sub(r"^#{1}\s.*\n?", "", cuerpo.strip(), flags=re.M)
        cuerpo = re.sub(r"^###+\s*(.+)$", r"**\1**", cuerpo, flags=re.M)
        cuerpo = re.sub(r"^(\s*[-*]) \[[ xX]\] ", r"\1 ", cuerpo, flags=re.M)

        # Lo que el usuario escribió antes: la ficha vacía que creó la app no cuenta
        mis_notas = ""
        if ruta.exists():
            previo = ruta.read_text(encoding="utf-8")
            if previo != self.bov._ficha(nombre, self.tipo):
                mis_notas = obsidian.mis_notas_de(ruta)

        otras = sorted({x for n in notas for x in _lista(n["texto"], self.t["otra"])})
        partes = [
            "\n".join(["---", f"tipo: {self.tipo}", f"grabaciones: {len(notas)}",
                       f"ultima: {notas[0]['fecha']:%Y-%m-%d}", f"huella: {huella(notas)}", obsidian.GENERADO,
                       *obsidian._yaml_lista(self.t["otra"], [f"[[{x}]]" for x in otras]),
                       "tags:", f"  - {self.tipo}", "---"]) + f"\n# {nombre}",
            cuerpo,
            bloque_pendientes(nombre, notas, self.tipo),
            "## Grabaciones\n\n" + "\n".join(
                f"- {n['fecha']:%Y-%m-%d %H:%M} [[{n['nombre']}|{n['titulo']}]]" for n in notas),
            f"{obsidian.MIS_NOTAS}\n\n{mis_notas}".rstrip(),
        ]
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text("\n\n".join(partes) + "\n", encoding="utf-8")
        return ruta
