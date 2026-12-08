"""Avisos para el celular, sin pasar por internet.

Se guardan en ``<bóveda>/.avisos/avisos.json``, que llega al celular por Syncthing junto con la
bóveda (Obsidian no muestra las carpetas que empiezan por punto). La app de Android lo revisa cada
15 minutos y muestra como notificación los avisos que aún no ha mostrado; al tocarla abre la nota.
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
MAX_AVISOS = 50
_cerrojo = threading.Lock()


class Avisos:
    def __init__(self, raiz_boveda: Path):
        self.raiz = Path(raiz_boveda)
        self.ruta = self.raiz / ".avisos" / "avisos.json"

    def leer(self) -> list[dict]:
        try:
            datos = json.loads(self.ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return datos.get("avisos", []) if isinstance(datos, dict) else []

    def agregar(self, titulo: str, texto: str = "", nota: Path | str | None = None, tipo: str = "") -> dict:
        """Añade un aviso. `nota`: ruta de la nota (absoluta o relativa a la bóveda) que abre al tocarlo."""
        if nota is not None:
            nota = Path(nota)
            if nota.is_absolute():
                try:
                    nota = nota.relative_to(self.raiz)
                except ValueError:
                    nota = None
        with _cerrojo:
            avisos = self.leer()
            ultimo = max((a.get("id", 0) for a in avisos), default=0)
            aviso = {
                "id": max(int(time.time() * 1000), ultimo + 1),  # creciente: el celular recuerda el último visto
                "cuando": datetime.now().isoformat(timespec="seconds"),
                "tipo": tipo,
                "titulo": titulo,
                "texto": texto,
                "nota": nota.with_suffix("").as_posix() if nota else "",
            }
            avisos = (avisos + [aviso])[-MAX_AVISOS:]
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            temporal = self.ruta.with_suffix(".tmp")
            temporal.write_text(json.dumps({"avisos": avisos}, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temporal, self.ruta)
        log.info("Aviso al celular: %s", titulo)
        return aviso
