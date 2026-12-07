"""Mantener limpia la carpeta de entrada (y, por Syncthing, el celular).

Los audios ya procesados que llevan cierto tiempo en la carpeta de entrada se mueven a la carpeta
de archivo del PC. Como la carpeta del celular es una carpeta de Syncthing, al salir de ella en el
PC también se borran del celular. En el PC se conservan para volver a escucharlos o reprocesarlos.
"""
from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

log = logging.getLogger("transcriptor")
DIA = 86400


def carpeta_archivo(config: dict) -> Path:
    cfg = config.get("limpieza", {})
    if cfg.get("carpeta_archivo"):
        return Path(cfg["carpeta_archivo"]).expanduser()
    return Path(config["carpeta_salida"]).parent / "audios"


def _libre(destino: Path) -> Path:
    n = 2
    candidato = destino
    while candidato.exists():
        candidato = destino.with_name(f"{destino.stem}_{n}{destino.suffix}")
        n += 1
    return candidato


def archivar_procesados(procesador, ahora: float | None = None) -> list[Path]:
    """Mueve al archivo los audios procesados que llevan `limpieza.archivar_tras_dias` en la entrada."""
    from .proceso import fecha_grabacion
    from .vigilante import es_audio

    dias = procesador.config.get("limpieza", {}).get("archivar_tras_dias", 0)
    entrada = Path(procesador.config["carpeta_entrada"])
    if not dias or not entrada.is_dir():
        return []
    ahora = ahora or time.time()
    archivo = carpeta_archivo(procesador.config)
    movidos = []
    for ruta in sorted(entrada.rglob("*")):
        if not ruta.is_file() or not es_audio(ruta, entrada):
            continue
        try:
            # Desde cuándo está aquí: la fecha del archivo, o la de la grabación si es más nueva
            # (la app de Android copia de la grabadora con la fecha del día de la copia)
            desde = max(ruta.stat().st_mtime, fecha_grabacion(ruta).timestamp())
            if ahora - desde < dias * DIA or not procesador.ya_procesado(ruta):
                continue
            destino = _libre(archivo / ruta.relative_to(entrada))
            destino.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(ruta), str(destino))
            movidos.append(destino)
        except OSError as e:
            log.warning("No se pudo archivar %s: %s", ruta.name, e)
    if movidos:
        log.info("Archivados %d audio(s) procesado(s) en %s (salen de la entrada y del celular).",
                 len(movidos), archivo)
    return movidos
