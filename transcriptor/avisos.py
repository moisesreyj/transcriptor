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


_cerrojo_alertas = threading.Lock()


class Alertas:
    """Avisos de que algo falla, sin repetirse: cada problema avisa como mucho una vez cada `cada_horas`,
    y cuando se arregla llega un aviso de que volvió a funcionar. El estado vive en la carpeta de salida."""

    def __init__(self, config: dict):
        self.ruta = Path(config["carpeta_salida"]) / ".alertas.json"
        cfg = config.get("obsidian", {})
        self.avisos = Avisos(Path(cfg["boveda"]).expanduser()) if cfg.get("activo") and cfg.get("boveda") else None

    def _leer(self) -> dict:
        try:
            return json.loads(self.ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _guardar(self, estado: dict) -> None:
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self.ruta.write_text(json.dumps(estado, ensure_ascii=False, indent=1), encoding="utf-8")

    def _avisar(self, titulo: str, texto: str) -> None:
        if self.avisos is None:
            return
        try:
            self.avisos.agregar(titulo, texto, tipo="alerta")
        except Exception:
            log.exception("No se pudo dejar la alerta para el celular")

    def alertar(self, clave: str, titulo: str, texto: str, cada_horas: float = 24, ahora: float | None = None) -> bool:
        """Avisa del problema `clave` si no se avisó en las últimas `cada_horas`. True si avisó."""
        ahora = time.time() if ahora is None else ahora
        with _cerrojo_alertas:
            estado = self._leer()
            if ahora - estado.get(clave, {}).get("avisado", 0) < cada_horas * 3600:
                return False
            estado[clave] = {"avisado": ahora, "texto": texto}
            self._guardar(estado)
        log.warning("Alerta: %s. %s", titulo, texto)
        self._avisar(titulo, texto)
        return True

    def resolver(self, clave: str, titulo: str, texto: str = "") -> bool:
        """Si había una alerta abierta con esa clave, la cierra y avisa que ya funciona. True si había."""
        with _cerrojo_alertas:
            estado = self._leer()
            if clave not in estado:
                return False
            del estado[clave]
            self._guardar(estado)
        log.info("Resuelto: %s", titulo)
        self._avisar(titulo, texto)
        return True


def explicar(error: BaseException) -> tuple[str | None, str]:
    """Traduce un error a algo que se entienda en el celular. Devuelve (causa común o None, texto).
    Con causa común (p. ej. la clave de Claude) todas las grabaciones comparten una sola alerta."""
    nombre, msg = type(error).__name__, str(error)
    bajo = msg.lower()
    if nombre == "AuthenticationError" or "x-api-key" in bajo or "authentication_error" in bajo:
        return "claude", "Claude rechazó la clave de la API (ANTHROPIC_API_KEY). Revísala en el PC."
    if "credit balance" in bajo:
        return "claude", "Se acabó el saldo de la API de Claude. Recarga en console.anthropic.com."
    if nombre in ("APIConnectionError", "ConnectError", "ConnectionError") or "connection" in bajo and "refused" in bajo:
        return "conexion", "No hay conexión con el servicio de resúmenes. Se reintenta sola."
    return None, (msg.strip().splitlines() or [nombre])[0][:200]
