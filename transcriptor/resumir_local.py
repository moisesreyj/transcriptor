"""Resumen 100 % local con Ollama (https://ollama.com). Nada sale de tu PC.

Los modelos locales tienen menos contexto que Claude. Por eso, si la transcripción
no cabe, se resume por partes: primero se sacan notas de cada fragmento y luego
se arma el resumen final con esas notas.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request

from .transcribir import Transcripcion

log = logging.getLogger("transcriptor")

RESERVA_SALIDA = 4096  # tokens que dejamos libres para la respuesta
RESERVA_PROMPT = 1500  # instrucciones + encabezado

PROMPT_NOTAS = """Estás leyendo la parte {i} de {n} de la transcripción automática de un audio en español.
Extrae notas detalladas y fieles de ESTA parte: ideas principales, datos, cifras, nombres,
decisiones, tareas (con responsable y fecha si se mencionan) y preguntas abiertas.
Conserva las marcas de tiempo [mm:ss] más relevantes. No inventes nada.
Responde solo con viñetas en Markdown."""


class ErrorOllama(RuntimeError):
    pass


def estimar_tokens(texto: str) -> int:
    # Aproximación conservadora para español: ~3 caracteres por token
    return len(texto) // 3 + 1


def _quitar_pensamiento(texto: str) -> str:
    # Algunos modelos (p. ej. qwen3, deepseek-r1) escriben su razonamiento entre <think> ... </think>
    return re.sub(r"<think>.*?</think>", "", texto, flags=re.S).strip()


def _chat(cfg: dict, sistema: str, usuario: str) -> str:
    url = cfg["url"].rstrip("/") + "/api/chat"
    cuerpo = {
        "model": cfg["modelo"],
        "messages": [{"role": "system", "content": sistema}, {"role": "user", "content": usuario}],
        "stream": False,
        "options": {"num_ctx": int(cfg["contexto_tokens"]), "temperature": 0.3},
    }
    if cfg.get("pensar") is not None:
        cuerpo["think"] = bool(cfg["pensar"])

    peticion = urllib.request.Request(
        url, data=json.dumps(cuerpo).encode("utf-8"), headers={"Content-Type": "application/json"}
    )
    # Ollama corre en tu red local: no pasar por proxies del sistema
    abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with abridor.open(peticion, timeout=int(cfg.get("tiempo_maximo", 1800))) as r:
            datos = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detalle = e.read().decode("utf-8", "replace")
        if e.code == 404:
            raise ErrorOllama(
                f"Ollama no tiene el modelo '{cfg['modelo']}'. Descárgalo con: ollama pull {cfg['modelo']}"
            ) from e
        raise ErrorOllama(f"Ollama respondió {e.code}: {detalle}") from e
    except urllib.error.URLError as e:
        raise ErrorOllama(
            f"No pude conectar con Ollama en {cfg['url']}. ¿Está abierto? (ollama serve)"
        ) from e

    texto = _quitar_pensamiento(datos.get("message", {}).get("content", ""))
    if not texto:
        raise ErrorOllama("Ollama devolvió una respuesta vacía.")
    return texto


def _partir(t: Transcripcion, max_tokens: int) -> list[str]:
    from .resumir import _mmss

    partes, actual, tam = [], [], 0
    for s in t.segmentos:
        linea = f"[{_mmss(s.inicio)}] {s.texto}"
        n = estimar_tokens(linea)
        if actual and tam + n > max_tokens:
            partes.append("\n".join(actual))
            actual, tam = [], 0
        actual.append(linea)
        tam += n
    if actual:
        partes.append("\n".join(actual))
    return partes


def resumir(t: Transcripcion, cfg_resumen: dict, nombre: str, encabezado: str) -> str:
    from .resumir import SISTEMA, texto_con_tiempos

    cfg = cfg_resumen["ollama"]
    disponible = int(cfg["contexto_tokens"]) - RESERVA_SALIDA - RESERVA_PROMPT
    texto = texto_con_tiempos(t)

    if estimar_tokens(texto) <= disponible:
        return _chat(cfg, SISTEMA, f"{encabezado}<transcripcion>\n{texto}\n</transcripcion>")

    # No cabe: resumen por partes
    partes = _partir(t, disponible)
    log.info("Transcripción larga: se resume en %d partes con %s", len(partes), cfg["modelo"])
    notas = []
    for i, parte in enumerate(partes, 1):
        log.info("  Parte %d/%d ...", i, len(partes))
        notas.append(f"### Parte {i}\n" + _chat(cfg, PROMPT_NOTAS.format(i=i, n=len(partes)), parte))

    juntas = "\n\n".join(notas)
    if estimar_tokens(juntas) > disponible:
        log.warning("Las notas siguen siendo largas para el contexto; considera subir contexto_tokens.")
    return _chat(
        cfg,
        SISTEMA,
        f"{encabezado}La transcripción era larga; estas son las notas de cada parte, en orden:\n\n"
        f"<notas>\n{juntas}\n</notas>",
    )
