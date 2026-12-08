"""Respaldo cifrado de todo lo importante con restic.

Se respaldan la salida (transcripciones, resúmenes, huellas de voz), la entrada, el archivo de
audios, la bóveda de Obsidian y el config.yaml. El repositorio puede ser una carpeta local que
Google Drive para escritorio sube a la nube, o un remoto de rclone ("rclone:gdrive:Respaldo").
Cada respaldo es una foto (snapshot) del momento; se conservan las de los últimos días, semanas
y meses. Sin la contraseña (``clave_archivo``) el respaldo no se puede abrir: guárdala aparte.
"""
from __future__ import annotations

import json
import logging
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

from .avisos import Alertas

log = logging.getLogger("transcriptor")
HORA = 3600
REINTENTO = HORA  # tras un fallo, se vuelve a intentar a la hora
NO_EXISTE = 10    # código de salida de restic cuando el repositorio no existe
INCOMPLETO = 3    # restic respaldó, pero no pudo leer algunos archivos
ALERTA_TRAS_HORAS = 48  # se avisa al celular si pasan 2 días sin un respaldo bueno
EXCLUIR = ["*.lock", ".trash", "~syncthing~*", "*.tmp", "*.partial"]


def clave_por_defecto() -> Path:
    return Path.home() / ".transcriptor" / "respaldo.clave"


def _ejecutar(cmd: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    import os

    opciones = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    return subprocess.run(cmd, env={**os.environ, **env}, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", **opciones)


class Respaldo:
    def __init__(self, config: dict, ejecutar=_ejecutar):
        self.config = config
        self.cfg = config.get("respaldo", {})
        self.ejecutar = ejecutar
        self.estado_ruta = Path(config["carpeta_salida"]) / ".respaldo.json"
        self._hilo: threading.Thread | None = None

    # ------------------------------------------------------------------ qué y dónde
    @property
    def activo(self) -> bool:
        return bool(self.cfg.get("activo") and self.cfg.get("repositorio"))

    @property
    def clave(self) -> Path:
        return Path(self.cfg["clave_archivo"]).expanduser() if self.cfg.get("clave_archivo") else clave_por_defecto()

    def rutas(self) -> list[Path]:
        from .limpieza import carpeta_archivo

        c = self.config
        candidatas = [Path(c["carpeta_salida"]), Path(c["carpeta_entrada"]), carpeta_archivo(c)]
        if c.get("obsidian", {}).get("activo") and c["obsidian"].get("boveda"):
            candidatas.append(Path(c["obsidian"]["boveda"]).expanduser())
        if c.get("hablantes", {}).get("biblioteca"):
            candidatas.append(Path(c["hablantes"]["biblioteca"]).expanduser())
        if c.get("_archivo_config"):
            candidatas.append(Path(c["_archivo_config"]))
        candidatas += [Path(r).expanduser() for r in self.cfg.get("rutas_extra", [])]
        vistas, rutas = set(), []
        for ruta in candidatas:
            ruta = ruta.resolve()
            if ruta.exists() and ruta not in vistas:
                vistas.add(ruta)
                rutas.append(ruta)
        return rutas

    def _env(self) -> dict[str, str]:
        return {"RESTIC_REPOSITORY": str(self.cfg["repositorio"]), "RESTIC_PASSWORD_FILE": str(self.clave)}

    def _restic(self, *args: str) -> subprocess.CompletedProcess:
        return self.ejecutar([str(self.cfg.get("restic") or "restic"), *args], self._env())

    # ------------------------------------------------------------------ estado
    def _estado(self) -> dict:
        try:
            return json.loads(self.estado_ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _guardar_estado(self, **cambios) -> None:
        estado = {**self._estado(), **cambios}
        self.estado_ruta.parent.mkdir(parents=True, exist_ok=True)
        self.estado_ruta.write_text(json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8")

    def toca(self, ahora: float | None = None) -> bool:
        """¿Ya pasó el tiempo desde el último respaldo bueno (y desde el último intento fallido)?"""
        if not self.activo:
            return False
        ahora = time.time() if ahora is None else ahora
        estado = self._estado()
        cada = float(self.cfg.get("cada_horas", 24)) * HORA
        return ahora - estado.get("ultimo", 0) >= cada and ahora - estado.get("intento", 0) >= REINTENTO

    # ------------------------------------------------------------------ hacer
    def preparar(self) -> None:
        """Crea la contraseña y el repositorio si aún no existen."""
        if not self.clave.exists():
            self.clave.parent.mkdir(parents=True, exist_ok=True)
            self.clave.write_text(secrets.token_urlsafe(32), encoding="utf-8")
            log.warning("Respaldo: se creó la contraseña en %s. Guárdala también en otro lugar seguro: "
                        "sin ella el respaldo no se puede abrir.", self.clave)
        r = self._restic("cat", "config")
        if r.returncode == 0:
            return
        if r.returncode != NO_EXISTE:
            raise RuntimeError(f"restic no pudo abrir el repositorio: {r.stderr.strip()[-500:]}")
        if not str(self.cfg["repositorio"]).startswith(("rclone:", "s3:", "sftp:", "rest:", "b2:", "azure:", "gs:")):
            Path(self.cfg["repositorio"]).expanduser().parent.mkdir(parents=True, exist_ok=True)
        r = self._restic("init")
        if r.returncode != 0:
            raise RuntimeError(f"restic no pudo crear el repositorio: {r.stderr.strip()[-500:]}")
        log.info("Respaldo: repositorio creado en %s", self.cfg["repositorio"])

    def hacer(self, ahora: float | None = None) -> bool:
        """Un respaldo completo y la limpieza de fotos viejas. True si salió bien."""
        ahora = time.time() if ahora is None else ahora
        try:
            self.preparar()
            rutas = self.rutas()
            if not rutas:
                raise RuntimeError("no hay nada que respaldar")
            args = ["backup", "--tag", "transcriptor", "--json"]
            for patron in EXCLUIR:
                args += ["--exclude", patron]
            r = self._restic(*args, *map(str, rutas))
            if r.returncode not in (0, INCOMPLETO):
                raise RuntimeError(f"falló restic backup: {r.stderr.strip()[-500:]}")
            if r.returncode == INCOMPLETO:
                log.warning("Respaldo: algunos archivos no se pudieron leer: %s", r.stderr.strip()[-500:])
            log.info("Respaldo hecho: %s", _resumen(r.stdout))
            k = self.cfg.get("conservar", {})
            r = self._restic("forget", "--tag", "transcriptor", "--prune",
                             "--keep-daily", str(k.get("diarios", 7)),
                             "--keep-weekly", str(k.get("semanales", 4)),
                             "--keep-monthly", str(k.get("mensuales", 12)))
            if r.returncode != 0:
                log.warning("Respaldo: no se pudieron limpiar las fotos viejas: %s", r.stderr.strip()[-500:])
        except Exception as e:
            self._guardar_estado(intento=ahora, error=str(e))
            log.error("Respaldo: %s (se reintenta en %d min)", e, REINTENTO // 60)
            ultimo = self._estado().get("ultimo", 0)
            if ahora - ultimo >= ALERTA_TRAS_HORAS * HORA:
                cuando = time.strftime("%Y-%m-%d %H:%M", time.localtime(ultimo)) if ultimo else "nunca"
                Alertas(self.config).alertar("respaldo", "⚠️ El respaldo no se está haciendo",
                                             f"Último respaldo bueno: {cuando}. Error: {str(e)[:200]}", ahora=ahora)
            return False
        self._guardar_estado(ultimo=ahora, intento=0, error="")
        Alertas(self.config).resolver("respaldo", "✅ El respaldo volvió a funcionar")
        return True

    def en_segundo_plano(self) -> None:
        """Si toca, respalda en otro hilo para no frenar el procesamiento."""
        if (self._hilo and self._hilo.is_alive()) or not self.toca():
            return
        self._hilo = threading.Thread(target=self.hacer, daemon=True, name="respaldo")
        self._hilo.start()

    def fotos(self) -> list[dict]:
        r = self._restic("snapshots", "--tag", "transcriptor", "--json")
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip()[-500:] or "restic snapshots falló")
        return json.loads(r.stdout or "[]")


def _resumen(salida_json: str) -> str:
    """Saca de la salida de `restic backup --json` cuántos archivos y bytes nuevos hubo."""
    for linea in reversed(salida_json.splitlines()):
        try:
            d = json.loads(linea)
        except ValueError:
            continue
        if d.get("message_type") == "summary":
            nuevos = d.get("files_new", 0) + d.get("files_changed", 0)
            mb = d.get("data_added", 0) / 1_000_000
            return f"{d.get('total_files_processed', 0)} archivos, {nuevos} nuevos o cambiados, {mb:.1f} MB subidos"
    return "sin resumen"
