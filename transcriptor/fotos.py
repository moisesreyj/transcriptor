"""Descripción de las fotos de los chats con Claude, para poder buscarlas en el segundo cerebro.

Cada foto se describe una sola vez (la caché la guarda ``Mensajes``); el texto queda debajo de la
foto en la nota del chat.
"""
from __future__ import annotations

import base64
from pathlib import Path

import anthropic

TIPOS = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}
MODELO = "claude-haiku-5-5"
MAX_BYTES = 5 * 1024 * 1024  # límite de la API por imagen (en base64 crece un tercio)

SISTEMA = (
    "Describes fotos que llegaron por WhatsApp para el archivo personal de quien las recibió, "
    "así podrá encontrarlas buscando por texto. Responde en español, en una o dos frases: qué se ve "
    "y para qué parece servir. Si la imagen tiene texto útil (un pantallazo, una factura, un "
    "documento, un tablero, una cotización), transcribe lo importante: nombres, cifras, fechas. "
    "Sin introducciones ni comentarios sobre la imagen."
)


class SinDescripcion(Exception):
    """La foto no se puede describir (formato, tamaño o rechazo del modelo); no se reintenta."""


def describir(ruta: Path, modelo: str = MODELO, cliente: anthropic.Anthropic | None = None) -> str:
    """Describe una foto con Claude (por defecto Haiku: barato y suficiente)."""
    tipo = TIPOS.get(ruta.suffix.lower())
    if not tipo:
        raise SinDescripcion(f"formato {ruta.suffix} no compatible")
    datos = ruta.read_bytes()
    if len(datos) * 4 / 3 > MAX_BYTES:
        raise SinDescripcion("la foto es demasiado grande")
    cliente = cliente or anthropic.Anthropic()  # usa ANTHROPIC_API_KEY o `ant auth login`
    # Si el modelo rechaza la foto por política, la API reintenta con otro (Haiku no lo admite)
    extra = {} if "haiku" in modelo else {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    r = cliente.beta.messages.create(
        model=modelo,
        max_tokens=2000,
        system=SISTEMA,
        output_config={"effort": "low"},
        **extra,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": tipo,
                                         "data": base64.standard_b64encode(datos).decode("ascii")}},
            {"type": "text", "text": "Describe esta foto."},
        ]}],
    )
    if r.stop_reason == "refusal":
        raise SinDescripcion("el modelo no quiso describirla")
    texto = " ".join("".join(b.text for b in r.content if b.type == "text").split())
    if not texto:
        raise SinDescripcion(f"respuesta vacía ({r.stop_reason})")
    return texto
