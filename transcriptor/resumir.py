"""Resumen, tareas y mapa conceptual con la API de Claude."""
from __future__ import annotations

import re

import anthropic

from .transcribir import Transcripcion

SISTEMA = """Eres un asistente que convierte transcripciones de audio en español \
(reuniones, clases, entrevistas, notas de voz) en notas claras y útiles.

La transcripción es automática: puede tener errores de reconocimiento. Corrígelos \
por contexto cuando sea obvio y no inventes datos que no estén en el audio.

Responde SOLO en Markdown con esta estructura exacta:

# <Título corto y descriptivo>

## Resumen
Un párrafo de 4 a 8 frases.

## Puntos clave
Lista de viñetas con las ideas principales. Si ayuda, añade la marca de tiempo [mm:ss].

## Decisiones
Viñetas. Escribe "Ninguna" si no hubo.

## Tareas y pendientes
Lista de casillas "- [ ] tarea (responsable)" con lo que se sepa. Si tiene fecha o plazo \
("mañana", "el lunes", "fin de mes"), conviértelo a la fecha exacta contando desde la fecha de la \
grabación y ponla al final así: "📅 2026-12-15". Si no hay fecha, no pongas nada. Escribe \
"Ninguna" si no hubo.

## Preguntas abiertas
Viñetas. Escribe "Ninguna" si no hubo.

## Mapa conceptual
Un bloque ```mermaid con un diagrama `mindmap` que organice los conceptos del audio \
(nodo raíz = tema central, 3 a 6 ramas, máximo 3 niveles). En los nodos usa texto \
simple, sin paréntesis, corchetes, llaves ni comillas.

## Etiquetas
Personas: nombres de las personas que hablan o se mencionan, separados por punto y coma \
(sin las etiquetas HABLANTE_N). Escribe "Ninguna" si no hay.
Temas: de 1 a 4 temas generales y reutilizables para clasificar esta nota entre muchas \
grabaciones (p. ej. "Derecho laboral; Presupuesto 2027"), separados por punto y coma.
Tipo: "nota personal" si es una sola persona hablando para sí misma (ideas, recordatorios, \
reflexiones, pendientes); si no, "reunión", "conversación", "clase" o "entrevista".

Si es una nota personal, escribe el resumen en primera persona, como una entrada de diario.

Si la transcripción indica quién habla ("[mm:ss] Nombre: texto"), usa los nombres en el \
resumen, las decisiones y los responsables de las tareas. Las etiquetas HABLANTE_N son \
personas aún no identificadas: menciónalas tal cual."""

PISTA_NOMBRES = """

Hay hablantes sin identificar: {etiquetas}. Al final, después del mapa conceptual, añade \
la sección "## Posibles nombres" con una viñeta por cada uno indicando su nombre probable \
y la evidencia (p. ej. "HABLANTE_2: probablemente Juan, le dicen 'gracias, Juan' [03:15]"). \
Si no hay evidencia, escribe "sin pistas"."""


def _mmss(segundos: float) -> str:
    m, s = divmod(int(segundos), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def texto_con_tiempos(t: Transcripcion) -> str:
    lineas = []
    for s in t.segmentos:
        quien = t.nombre(s)
        lineas.append(f"[{_mmss(s.inicio)}] {quien}: {s.texto}" if quien else f"[{_mmss(s.inicio)}] {s.texto}")
    return "\n".join(lineas)


def sin_identificar(t: Transcripcion) -> list[str]:
    """Etiquetas de hablantes que aún no tienen nombre (siguen como HABLANTE_N)."""
    vistos = []
    for s in t.segmentos:
        if s.hablante and t.nombre(s) == s.hablante and s.hablante not in vistos:
            vistos.append(s.hablante)
    return vistos


class ErrorResumen(RuntimeError):
    pass


def _encabezado(t: Transcripcion, cfg: dict, nombre: str, extra: str = "") -> str:
    contexto = f"\nContexto del usuario: {cfg['contexto']}" if cfg.get("contexto") else ""
    pendientes = sin_identificar(t)
    pista = PISTA_NOMBRES.format(etiquetas=", ".join(pendientes)) if pendientes else ""
    extra = f"\n{extra}" if extra else ""
    return f"Archivo: {nombre}\nDuración: {_mmss(t.duracion)}{contexto}{extra}{pista}\n\n"


def resumir(t: Transcripcion, cfg: dict, nombre: str, cliente=None, extra: str = "") -> str:
    """Genera el resumen en Markdown con el motor configurado (claude u ollama).

    `extra`: indicaciones adicionales para el encabezado (p. ej. temas y personas que ya existen).
    """
    motor = cfg.get("motor", "claude")
    encabezado = _encabezado(t, cfg, nombre, extra)
    if motor == "claude":
        texto = _resumir_claude(t, cfg, encabezado, cliente)
    elif motor == "ollama":
        from . import resumir_local

        texto = resumir_local.resumir(t, cfg, nombre, encabezado)
    else:
        raise ValueError(f"Motor de resumen desconocido: {motor}")
    return limpiar_mermaid(texto)


def _resumir_claude(t: Transcripcion, cfg: dict, encabezado: str, cliente: anthropic.Anthropic | None) -> str:
    cliente = cliente or anthropic.Anthropic()  # usa ANTHROPIC_API_KEY o `ant auth login`
    mensaje = f"{encabezado}<transcripcion>\n{texto_con_tiempos(t)}\n</transcripcion>"

    # Streaming: evita timeouts con transcripciones largas.
    # fallbacks="default": si el modelo rechaza por política, la API reintenta con otro modelo.
    with cliente.beta.messages.stream(
        model=cfg["modelo"],
        max_tokens=16000,
        system=SISTEMA,
        output_config={"effort": cfg.get("esfuerzo", "medium")},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": mensaje}],
    ) as stream:
        respuesta = stream.get_final_message()

    if respuesta.stop_reason == "refusal":
        raise ErrorResumen("El modelo no quiso procesar esta transcripción.")
    texto = "".join(b.text for b in respuesta.content if b.type == "text").strip()
    if not texto:
        raise ErrorResumen(f"Respuesta vacía (stop_reason={respuesta.stop_reason}).")
    if respuesta.stop_reason == "max_tokens":
        texto += "\n\n> ⚠️ El resumen quedó cortado por longitud."
    return texto


def chat(cfg: dict, sistema: str, usuario: str, cliente=None, max_tokens: int = 4000,
         esfuerzo: str = "low") -> str:
    """Una pregunta suelta al motor configurado (`cfg` = sección "resumen"): Claude u Ollama."""
    if cfg.get("motor", "claude") == "ollama":
        from . import resumir_local

        return resumir_local._chat(cfg["ollama"], sistema, usuario)
    cliente = cliente or anthropic.Anthropic()
    with cliente.beta.messages.stream(
        model=cfg["modelo"],
        max_tokens=max_tokens,
        system=sistema,
        output_config={"effort": esfuerzo},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": usuario}],
    ) as stream:
        r = stream.get_final_message()
    if r.stop_reason == "refusal":
        raise ErrorResumen("El modelo no quiso responder.")
    texto = "".join(b.text for b in r.content if b.type == "text").strip()
    if not texto:
        raise ErrorResumen(f"Respuesta vacía (stop_reason={r.stop_reason}).")
    return texto


_PROHIBIDOS_NODO = re.compile(r'[()\[\]{}"`]')


def limpiar_mermaid(markdown: str) -> str:
    """Quita de los nodos del mindmap los símbolos que rompen Mermaid (los modelos pequeños los usan mucho)."""

    def arreglar(m: re.Match) -> str:
        lineas = m.group(2).splitlines()
        if not lineas or lineas[0].strip() != "mindmap":
            return m.group(0)
        salida = [lineas[0]]
        for linea in lineas[1:]:
            contenido = linea.strip()
            if not contenido or contenido.startswith("root"):
                salida.append(linea)
                continue
            sangria = linea[: len(linea) - len(linea.lstrip())]
            limpio = _PROHIBIDOS_NODO.sub("", contenido).strip()
            if limpio:
                salida.append(sangria + limpio)
        return m.group(1) + "\n".join(salida) + "\n```"

    return re.sub(r"(```mermaid\s*\n)(.*?)\n?```", arreglar, markdown, flags=re.S)
