"""Preguntarle al segundo cerebro: la nota "Preguntas" de Obsidian (también desde el celular).

El usuario escribe "Pregunta: ..." en la nota; el PC busca en las notas de las grabaciones y el
modelo responde debajo, con enlaces [[...]] a las grabaciones de donde sacó la respuesta.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from . import obsidian

log = logging.getLogger("transcriptor")
_cerrojo = threading.Lock()

RESPUESTAS = "## Respuestas"
_PREGUNTA = re.compile(r"^\s*\**Pregunta\**\s*:\**\s*(.*?)\s*$", re.I)
MAX_CATALOGO = 400        # notas más recientes que se le muestran al modelo para elegir
MAX_ELEGIDAS = 8          # notas que se leen completas para responder
MAX_POR_NOTA = 120_000    # caracteres por nota (una hora de conversación cabe completa)
MAX_TOTAL = 360_000

AYUDA = ("Escribe tu pregunta después de **Pregunta:** y deja de escribir. En uno o dos minutos la "
         "respuesta aparece abajo, con enlaces a las grabaciones de donde salió. Puedes poner varias "
         "líneas **Pregunta:**.")

SISTEMA_ELEGIR = """Eres el buscador del segundo cerebro de una persona: notas de sus grabaciones \
(reuniones, conversaciones, notas de voz). Te doy un catálogo de notas y una pregunta. Devuelve \
SOLO un arreglo JSON con los nombres exactos de las notas (como aparecen entre [[ ]]) que \
probablemente contienen la respuesta, de la más a la menos útil, máximo {n}. Si ninguna sirve, \
devuelve []."""

SISTEMA_RESPONDER = """Eres el segundo cerebro de una persona: respondes sus preguntas usando \
SOLO las notas de sus grabaciones que te doy (resúmenes y transcripciones automáticas, que pueden \
tener errores de reconocimiento). Hoy es {hoy}.

Reglas:
- Responde en español, directo y breve (lo va a leer en el celular). Usa viñetas si ayudan.
- Cita de dónde sale cada dato con un enlace a la nota: [[nombre exacto de la nota]]. \
Puedes añadir la marca de tiempo [mm:ss] de la transcripción.
- Di las fechas de las grabaciones cuando importen ("el 6 de diciembre...").
- Si las notas no tienen la respuesta, dilo claramente; no inventes.
- No uses títulos (#). Usa **negrita** si necesitas resaltar."""


def preguntas_de(texto: str) -> list[str]:
    """Preguntas escritas antes de la sección de respuestas."""
    arriba = texto.split(f"\n{RESPUESTAS}", 1)[0]
    return [m.group(1) for linea in arriba.splitlines() if (m := _PREGUNTA.match(linea)) and m.group(1)]


def _sin_titulos(markdown: str) -> str:
    """La respuesta va dentro de la nota: sus títulos romperían la estructura."""
    return re.sub(r"^#+\s*(.+)$", r"**\1**", markdown.strip(), flags=re.M)


class Preguntas:
    def __init__(self, procesador):
        self.p = procesador
        self.bov = procesador.boveda()
        if self.bov:
            cfg = procesador.config["obsidian"]
            self.nota = self.bov.raiz / f'{cfg.get("nota_preguntas", "Preguntas")}.md'
            self.espera = cfg.get("espera_pregunta", 30)

    # --- la nota ---
    def _escribir(self, respuestas_previas: str, nuevas: list[str] = (), abiertas: list[str] = ()) -> None:
        entrada = "\n".join(f"Pregunta: {x}" for x in abiertas) or "Pregunta:"
        partes = ["---\ntipo: preguntas\n" + obsidian.GENERADO + "\n---\n# Preguntas", AYUDA, entrada,
                  RESPUESTAS]
        cuerpo = "\n\n".join([*nuevas, respuestas_previas.strip()]).strip()
        if cuerpo:
            partes.append(cuerpo)
        obsidian._escribir_si_cambia(self.nota, "\n\n".join(partes) + "\n")

    def revisar(self) -> int:
        """Responde las preguntas nuevas de la nota. Devuelve cuántas respondió."""
        if not self.bov:
            return 0
        with _cerrojo:
            if not self.nota.exists():
                self._escribir("")
                return 0
            if time.time() - self.nota.stat().st_mtime < self.espera:
                return 0  # quizá todavía está escribiendo (o sincronizando desde el celular)
            texto = self.nota.read_text(encoding="utf-8")
            preguntas = preguntas_de(texto)
            if not preguntas:
                return 0
            previas = texto.split(f"\n{RESPUESTAS}\n", 1)[1] if f"\n{RESPUESTAS}\n" in texto else ""
            nuevas = []
            for pregunta in preguntas:
                log.info("Pregunta al segundo cerebro: %s", pregunta)
                try:
                    respuesta = self.responder(pregunta)
                except Exception as e:
                    log.exception("No se pudo responder la pregunta")
                    respuesta = f"No pude responder: {e}"
                nuevas.insert(0, f"### {pregunta}\n*{datetime.now():%Y-%m-%d %H:%M}*\n\n{respuesta}")
            # Releer por si escribió algo más mientras se respondía (se pierde solo si cambió las mismas líneas)
            actual = self.nota.read_text(encoding="utf-8")
            abiertas = [x for x in preguntas_de(actual) if x not in preguntas]  # quedan para la próxima vuelta
            if f"\n{RESPUESTAS}\n" in actual:
                previas = actual.split(f"\n{RESPUESTAS}\n", 1)[1]
            self._escribir(previas, nuevas, abiertas)
            return len(preguntas)

    # --- buscar y responder ---
    def _notas(self) -> list[dict]:
        return self.bov._leer_notas()[:MAX_CATALOGO]

    @staticmethod
    def _ficha(n: dict) -> str:
        texto = n["texto"]
        personas = re.findall(r'^  - "\[\[(.+?)\]\]"', texto.split("\ntemas:", 1)[0], re.M)
        temas = re.findall(r'^  - "\[\[(.+?)\]\]"', texto.split("\ntemas:", 1)[1].split("\n---", 1)[0], re.M) \
            if "\ntemas:" in texto else []
        m = re.search(r"^## Resumen\s*\n(.*?)(?=^## |\Z)", texto, re.S | re.M)
        resumen = re.sub(r"\s+", " ", m.group(1)).strip()[:700] if m else ""
        return (f"- [[{n['nombre']}]] | {n['fecha']:%Y-%m-%d %H:%M} | personas: {', '.join(personas) or '-'}"
                f" | temas: {', '.join(temas) or '-'} | {resumen}")

    def _elegir(self, pregunta: str, notas: list[dict]) -> list[dict]:
        if len(notas) <= MAX_ELEGIDAS:
            return notas
        catalogo = "\n".join(self._ficha(n) for n in notas)
        texto = self._chat(SISTEMA_ELEGIR.format(n=MAX_ELEGIDAS),
                           f"<catalogo>\n{catalogo}\n</catalogo>\n\nPregunta: {pregunta}", 1000)
        m = re.search(r"\[.*\]", texto, re.S)
        try:
            nombres = json.loads(m.group(0)) if m else []
        except json.JSONDecodeError:
            nombres = re.findall(r'"([^"]+)"', m.group(0))
        por_nombre = {n["nombre"]: n for n in notas}
        return [por_nombre[x] for x in nombres if isinstance(x, str) and x in por_nombre][:MAX_ELEGIDAS]

    def responder(self, pregunta: str) -> str:
        notas = self._notas()
        if not notas:
            return "Todavía no hay grabaciones en el segundo cerebro."
        elegidas = self._elegir(pregunta, notas)
        if not elegidas:
            return "No encontré nada sobre eso en tus grabaciones."
        bloques, total = [], 0
        for n in elegidas:
            contenido = n["texto"]
            if len(contenido) > MAX_POR_NOTA:
                contenido = contenido[:MAX_POR_NOTA] + "\n[... transcripción recortada ...]"
            if total + len(contenido) > MAX_TOTAL:
                break
            total += len(contenido)
            bloques.append(f'<nota nombre="{n["nombre"]}">\n{contenido}\n</nota>')
        hoy = datetime.now().strftime("%Y-%m-%d")
        texto = self._chat(SISTEMA_RESPONDER.format(hoy=hoy),
                           "\n\n".join(bloques) + f"\n\nPregunta: {pregunta}", 4000)
        return _sin_titulos(texto)

    def _chat(self, sistema: str, usuario: str, max_tokens: int) -> str:
        cfg = self.p.config["resumen"]
        if cfg.get("motor", "claude") == "ollama":
            from . import resumir_local

            return resumir_local._chat(cfg["ollama"], sistema, usuario)
        import anthropic

        cliente = self.p.cliente_claude or anthropic.Anthropic()
        with cliente.beta.messages.stream(
            model=cfg["modelo"],
            max_tokens=max_tokens,
            system=sistema,
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": usuario}],
        ) as stream:
            r = stream.get_final_message()
        texto = "".join(b.text for b in r.content if b.type == "text").strip()
        if not texto:
            raise RuntimeError(f"Respuesta vacía (stop_reason={r.stop_reason}).")
        return texto
