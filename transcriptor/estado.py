"""Qué está haciendo el PC, para verlo en el celular sin preguntar.

Se guarda en ``<bóveda>/.avisos/estado.json`` y llega al celular por Syncthing, como los avisos.
Solo lo escribe "vigilar": al empezar y terminar cada grabación, en cada etapa y cada pocos
minutos aunque no haya nada (``pc`` es la hora de la última vez: si es vieja, el PC está apagado
o Syncthing no está pasando los cambios).

    {"pc": "2026-12-21T21:30:00",
     "procesando": {"archivo": "261219_0100.mp3", "etapa": "Transcribiendo", "desde": "..."} | null,
     "en_cola": 2,
     "ultimo": {"titulo": "2026-12-19 0100 Dispositivo de audio...", "cuando": "...", "nota": "Grabaciones/..."} | null,
     "error": {"archivo": "...", "texto": "...", "cuando": "..."} | null}
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("transcriptor")
LATIDO = 300  # segundos: cada cuánto se reescribe aunque no cambie nada


def _ahora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _mas_reciente(raiz: Path) -> dict | None:
    """La última nota de grabación de la bóveda, para la primera vez (aún sin estado guardado)."""
    try:
        nota = max((raiz / "Grabaciones").glob("*.md"), key=lambda r: r.stat().st_mtime, default=None)
    except OSError:
        return None
    if nota is None:
        return None
    cuando = datetime.fromtimestamp(nota.stat().st_mtime).isoformat(timespec="seconds")
    return {"titulo": nota.stem, "cuando": cuando, "nota": nota.relative_to(raiz).with_suffix("").as_posix()}


class Estado:
    def __init__(self, raiz_boveda: Path | None):
        self.ruta = Path(raiz_boveda) / ".avisos" / "estado.json" if raiz_boveda else None
        self._cerrojo = threading.Lock()
        self._ultima = 0.0
        previo = self._leer()
        # Lo último hecho sigue valiendo tras reiniciar; lo que estaba en curso no
        self.datos = {"pc": _ahora(), "procesando": None, "en_cola": 0,
                      "ultimo": previo.get("ultimo"), "error": previo.get("error")}
        if not self.datos["ultimo"] and raiz_boveda:
            self.datos["ultimo"] = _mas_reciente(Path(raiz_boveda))
        self._guardar()  # al arrancar: el celular ve enseguida que el PC está encendido

    def _leer(self) -> dict:
        try:
            d = json.loads(self.ruta.read_text(encoding="utf-8")) if self.ruta else {}
        except (OSError, ValueError):
            return {}
        return d if isinstance(d, dict) else {}

    def _guardar(self) -> None:
        if self.ruta is None:
            return
        self.datos["pc"] = _ahora()
        try:
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            temporal = self.ruta.with_suffix(".tmp")
            temporal.write_text(json.dumps(self.datos, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temporal, self.ruta)
            self._ultima = time.time()
        except OSError:
            log.debug("No se pudo escribir el estado para el celular", exc_info=True)

    def empezar(self, archivo: str, en_cola: int) -> None:
        with self._cerrojo:
            self.datos.update(procesando={"archivo": archivo, "etapa": "Esperando", "desde": _ahora()},
                              en_cola=max(en_cola, 0))
            self._guardar()

    def etapa(self, texto: str) -> None:
        with self._cerrojo:
            if self.datos.get("procesando"):
                self.datos["procesando"]["etapa"] = texto
                self._guardar()

    def terminar(self, en_cola: int, nota: Path | None = None, raiz: Path | None = None,
                 error: str = "") -> None:
        with self._cerrojo:
            actual = self.datos.get("procesando") or {}
            if not actual:
                pass  # falló antes de empezar (p. ej. el archivo seguía copiándose)
            elif error:
                self.datos["error"] = {"archivo": actual.get("archivo", ""), "texto": error, "cuando": _ahora()}
            else:
                titulo = nota.stem if nota else actual.get("archivo", "")
                relativa = ""
                if nota and raiz:
                    try:
                        relativa = Path(nota).relative_to(raiz).with_suffix("").as_posix()
                    except ValueError:
                        pass
                self.datos["ultimo"] = {"titulo": titulo, "cuando": _ahora(), "nota": relativa}
                if (self.datos.get("error") or {}).get("archivo") == actual.get("archivo"):
                    self.datos["error"] = None
            self.datos.update(procesando=None, en_cola=max(en_cola, 0))
            self._guardar()

    def cola(self, en_cola: int) -> None:
        """Cuántas esperan; se escribe solo si cambió."""
        with self._cerrojo:
            if self.datos.get("en_cola") != en_cola:
                self.datos["en_cola"] = max(en_cola, 0)
                self._guardar()

    def latido(self) -> None:
        """Para que el celular sepa que el PC sigue encendido."""
        with self._cerrojo:
            if time.time() - self._ultima >= LATIDO:
                self._guardar()
