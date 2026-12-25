"""Carga de configuración desde YAML con valores por defecto."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

# Carpetas de la entrada cuyos audios no son grabaciones (notas de voz de WhatsApp: van a los chats)
CARPETAS_SIN_GRABACIONES = {"whatsapp"}
EXTENSIONES_AUDIO = {".mp3", ".wav", ".m4a", ".ogg", ".opus", ".flac", ".wma", ".aac", ".mp4"}

POR_DEFECTO: dict[str, Any] = {
    "carpeta_entrada": "entrada",
    "carpeta_salida": "salida",
    "transcripcion": {
        "motor": "faster-whisper",
        "modelo": "large-v3-turbo",
        "dispositivo": "cpu",
        "tipo_computo": "int8",
        "idioma": "es",
        "hilos": 0,
        "vad": True,
        "whisper_cpp": {"ejecutable": "whisper-cli", "modelo": ""},
    },
    "resumen": {
        "activo": True,
        "motor": "claude",
        "modelo": "claude-opus-5-5",
        "esfuerzo": "medium",
        "contexto": "",
        "ollama": {
            "url": "http://localhost:11434",
            "modelo": "qwen3:8b",
            "contexto_tokens": 16384,
            "pensar": False,
            "tiempo_maximo": 1800,
        },
    },
    "hablantes": {
        "activo": False,
        "modelo": "pyannote/speaker-diarization-community-1",
        "token_huggingface": "",
        "dispositivo": "cpu",
        "num_speakers": None,
        "min_speakers": None,
        "max_speakers": None,
        "umbral_automatico": 0.65,
        "umbral_sugerencia": 0.40,
        "max_muestras_por_persona": 20,
        "biblioteca": "",
    },
    "grabadora": {
        "activo": True,
        "nombres": ["IC RECORDER"],
        "carpeta": "REC_FILE",
        "subcarpeta": "grabadora",
        "borrar_tras_copiar": False,
        "borrar_tras_dias": 0,  # borra de la grabadora lo ya copiado cuando la grabación tiene más de N días
        "intervalo": 5,
    },
    "obsidian": {
        "activo": False,
        "boveda": "",
        "carpeta_notas": "Grabaciones",
        "carpeta_personas": "Personas",
        "carpeta_temas": "Temas",
        "carpeta_diario": "Diario",
        "nota_pendientes": "Pendientes",
        "nota_voces": "Voces por nombrar",
        "carpeta_voces": "Voces",
        "nota_preguntas": "Preguntas",
        "espera_pregunta": 30,
        "nota_buscar": "Buscar",
        "carpeta_trabajo": "Trabajo",
        "carpeta_semanas": "Semanas",
        "hora_cierre_semana": 20,
        "hora_pendientes": 7,
        "incluir_transcripcion": True,
    },
    "limpieza": {
        "archivar_tras_dias": 0,  # audios procesados: salen de la entrada (y del celular) tras N días
        "carpeta_archivo": "",    # por defecto: "audios" junto a la carpeta de salida
    },
    "respaldo": {
        "activo": False,
        "restic": "restic",       # ruta a restic.exe si no está en el PATH
        "repositorio": "",        # carpeta (p. ej. sincronizada con Google Drive) o rclone:remoto:ruta
        "clave_archivo": "",      # por defecto ~/.transcriptor/respaldo.clave (se crea sola)
        "cada_horas": 24,
        "rutas_extra": [],
        "conservar": {"diarios": 7, "semanales": 4, "mensuales": 12},
    },
    "gmail": {
        "activo": False,
        "carpeta": "Correos",     # carpeta de la bóveda con una nota por correo
        "consulta": "-in:spam -in:trash -in:chats -category:promotions -category:social -category:forums",
        "dias_iniciales": 30,     # la primera vez, trae los correos de los últimos N días
        "cada_minutos": 15,
        "max_por_vuelta": 300,
    },
    "mensajes": {
        "activo": True,
        "carpeta": "Mensajes",    # carpeta de la bóveda: una nota por chat y por día
        "origen": "",             # dónde llegan del celular; por defecto, la carpeta de entrada
        "describir_fotos": True,  # Claude describe las fotos de los chats elegidos (solo con motor claude)
        "modelo_fotos": "claude-haiku-5-5",  # barato y suficiente para describir fotos
    },
    "mcp_red": {                  # segundo cerebro para otro PC (python -m transcriptor.mcp_servidor --red)
        "puerto": 8765,           # solo en 127.0.0.1: Tailscale lo lleva al otro PC
        "temas": ["Desarrollo de software", "Pruebas de software", "Gestión de reuniones"],
        "temas_junto": ["Organización personal"],  # pueden acompañar a los de arriba, pero no bastan solos
        "notas_excluidas": [],    # nombres de notas que no se muestran aunque el tema coincida
        "guardar": True,          # el otro PC puede guardar notas, solo en obsidian.carpeta_trabajo
        "clave_archivo": "",      # por defecto ~/.transcriptor/mcp-red.clave (se crea sola)
    },
    "espera_archivo_estable": 5,
    "revision_periodica": 60,
}


def _mezclar(base: dict, extra: dict) -> dict:
    for clave, valor in extra.items():
        if isinstance(valor, dict) and isinstance(base.get(clave), dict):
            _mezclar(base[clave], valor)
        else:
            base[clave] = valor
    return base


def cargar(ruta: str | Path | None) -> dict[str, Any]:
    config = copy.deepcopy(POR_DEFECTO)
    if ruta and Path(ruta).exists():
        with open(ruta, encoding="utf-8") as f:
            _mezclar(config, yaml.safe_load(f) or {})
        config["_archivo_config"] = Path(ruta).resolve()
    config["carpeta_entrada"] = Path(config["carpeta_entrada"]).expanduser()
    config["carpeta_salida"] = Path(config["carpeta_salida"]).expanduser()
    return config
