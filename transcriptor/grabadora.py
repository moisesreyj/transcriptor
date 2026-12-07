"""Detecta la grabadora (p. ej. Sony ICD-PX470) conectada por USB y copia sus audios nuevos a la carpeta de entrada.

La grabadora aparece como una o dos memorias USB (memoria interna y microSD), sin etiqueta.
Se reconoce por el nombre del dispositivo USB ("SONY IC RECORDER") y solo se copian las
grabaciones (carpetas REC_FILE y PRIVATE/SONY/REC_FILE), no la música.
"""
from __future__ import annotations

import filecmp
import json
import logging
import os
import shutil
import string
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from .config import EXTENSIONES_AUDIO

log = logging.getLogger("transcriptor")

_DRIVE_REMOVABLE, _DRIVE_FIXED = 2, 3


def _dispositivo_windows(letra: str) -> str:
    """Fabricante y modelo del disco de una unidad, p. ej. "SONY IC RECORDER" ("" si no se sabe)."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wintypes.HANDLE
    manejador = k32.CreateFileW(f"\\\\.\\{letra}:", 0, 3, None, 3, 0, None)  # sin acceso: solo consultar
    if manejador in (None, wintypes.HANDLE(-1).value):
        return ""
    try:
        consulta = (ctypes.c_ulong * 3)(0, 0, 0)  # StorageDeviceProperty, PropertyStandardQuery
        salida = ctypes.create_string_buffer(1024)
        leidos = wintypes.DWORD()
        if not k32.DeviceIoControl(wintypes.HANDLE(manejador), 0x2D1400, consulta, ctypes.sizeof(consulta),
                                   salida, len(salida), ctypes.byref(leidos), None):
            return ""
        datos = salida.raw[: leidos.value]

        def texto(pos_offset: int) -> str:
            ini = int.from_bytes(datos[pos_offset:pos_offset + 4], "little")
            if not ini or ini >= len(datos):
                return ""
            return datos[ini:datos.index(b"\0", ini)].decode("ascii", "replace").strip()

        return " ".join(p for p in (texto(12), texto(16)) if p)  # VendorId, ProductId
    finally:
        k32.CloseHandle(wintypes.HANDLE(manejador))


def unidades() -> list[tuple[Path, str, str]]:
    """Unidades conectadas: (raíz, etiqueta de volumen, fabricante y modelo del dispositivo)."""
    if sys.platform == "win32":
        import ctypes

        k32 = ctypes.windll.kernel32
        k32.SetErrorMode(1)  # sin ventanas de "inserte un disco" en lectores vacíos
        mascara = k32.GetLogicalDrives()
        res = []
        for i, letra in enumerate(string.ascii_uppercase):
            raiz = f"{letra}:\\"
            # Las unidades de red o de CD pueden tardar o colgarse: solo locales
            if not (mascara >> i & 1) or k32.GetDriveTypeW(raiz) not in (_DRIVE_REMOVABLE, _DRIVE_FIXED):
                continue
            buf = ctypes.create_unicode_buffer(261)
            if k32.GetVolumeInformationW(raiz, buf, len(buf), None, None, None, None, 0):
                res.append((Path(raiz), buf.value, _dispositivo_windows(letra)))
        return res
    # macOS / Linux: la carpeta de montaje lleva el nombre de la etiqueta
    usuario = os.environ.get("USER", "")
    bases = [Path("/Volumes")] + ([Path("/media") / usuario, Path("/run/media") / usuario] if usuario else [])
    return [(d, d.name, "") for b in bases if b.is_dir() for d in b.iterdir() if d.is_dir()]


def audios_en(raiz: Path, carpeta: str = "") -> list[Path]:
    """Audios de la unidad; con `carpeta`, solo los que estén dentro de una carpeta con ese nombre."""
    carpeta = carpeta.upper()
    res = []
    for actual, dirs, archivos in os.walk(raiz, onerror=lambda e: None):
        dirs[:] = [d for d in dirs if not d.startswith((".", "$")) and d != "System Volume Information"]
        partes = {p.upper() for p in Path(actual).relative_to(raiz).parts}
        if carpeta and carpeta not in partes:
            continue
        for nombre in archivos:
            ruta = Path(actual) / nombre
            if ruta.suffix.lower() in EXTENSIONES_AUDIO and not nombre.startswith("."):
                res.append(ruta)
    return sorted(res)


class Importador:
    def __init__(self, config: dict, ya_procesado: Callable[[Path], bool] | None = None):
        self.cfg = config["grabadora"]
        self.entrada = Path(config["carpeta_entrada"]) / (self.cfg.get("subcarpeta") or "")
        self.ruta_registro = Path(config["carpeta_salida"]) / ".importados.json"
        self.ya_procesado = ya_procesado

    # --- detección ---
    def es_grabadora(self, etiqueta: str, dispositivo: str = "") -> bool:
        """Coincide si algún nombre configurado es la etiqueta de la unidad o aparece en el nombre del dispositivo."""
        etiqueta, dispositivo = etiqueta.strip().upper(), " ".join(dispositivo.upper().split())
        for nombre in self.cfg["nombres"]:
            nombre = " ".join(nombre.upper().split())
            if nombre and (nombre == etiqueta or nombre in dispositivo):
                return True
        return False

    def buscar(self) -> list[Path]:
        return [raiz for raiz, etq, disp in unidades() if self.es_grabadora(etq, disp)]

    # --- registro: lo ya copiado no se vuelve a copiar ---
    def _registro(self) -> dict:
        if self.ruta_registro.exists():
            return json.loads(self.ruta_registro.read_text(encoding="utf-8"))
        return {}

    def _guardar_registro(self, registro: dict) -> None:
        self.ruta_registro.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.ruta_registro.with_name(self.ruta_registro.name + ".tmp")
        tmp.write_text(json.dumps(registro, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.ruta_registro)

    @staticmethod
    def _clave(ruta: Path) -> str:
        st = ruta.stat()
        return f"{ruta.name}|{st.st_size}|{int(st.st_mtime)}"

    def _destino_libre(self, nombre: str) -> Path:
        destino = self.entrada / nombre
        n = 2
        while destino.exists():
            destino = self.entrada / f"{Path(nombre).stem}_{n}{Path(nombre).suffix}"
            n += 1
        return destino

    def _procesado(self, ruta: Path) -> bool:
        try:
            return bool(self.ya_procesado and self.ya_procesado(ruta))
        except Exception:  # p. ej. el registro de procesados se está escribiendo justo ahora
            return False

    # --- copia ---
    def importar(self, raiz: Path, filtrar: bool = True) -> list[Path]:
        """Copia los audios nuevos de `raiz` a la carpeta de entrada. Devuelve las copias nuevas."""
        raiz = Path(raiz)
        audios = audios_en(raiz, self.cfg.get("carpeta", "") if filtrar else "")
        if filtrar and self.cfg.get("carpeta") and not audios and audios_en(raiz):
            log.warning(
                "En %s hay audios, pero ninguno dentro de una carpeta %r. Revisa grabadora.carpeta en config.yaml.",
                raiz, self.cfg["carpeta"],
            )
        registro = self._registro()
        ya_copiados = set(registro)  # de conexiones anteriores: candidatos a borrar de la grabadora
        borrar = bool(self.cfg.get("borrar_tras_copiar"))
        nuevos: list[Path] = []
        completo = True
        for ruta in audios:
            parcial = None
            try:
                clave = self._clave(ruta)
                if clave in registro:
                    continue
                if self._procesado(ruta):
                    # Ya se había transcrito (copiado a mano antes): no hace falta otra copia
                    registro[clave] = "(ya procesado)"
                    self._guardar_registro(registro)
                    continue
                self.entrada.mkdir(parents=True, exist_ok=True)
                destino = self._destino_libre(ruta.name)
                # Nombre oculto mientras copia, para que el vigilante no lo tome a medias
                parcial = destino.with_name(f".{destino.name}.parcial")
                shutil.copy2(ruta, parcial)  # copy2 conserva la fecha: la carpeta de salida usa la de la grabación
                if parcial.stat().st_size != ruta.stat().st_size:
                    raise OSError("la copia quedó incompleta")
                os.replace(parcial, destino)
                parcial = None
                registro[clave] = destino.name
                self._guardar_registro(registro)
                nuevos.append(destino)
                log.info("  Copiado %s", ruta.name)
                if borrar:
                    if filecmp.cmp(ruta, destino, shallow=False):
                        ruta.unlink()
                    else:
                        log.warning("  %s no coincide con su copia; no se borra de la grabadora.", ruta.name)
            except OSError as e:
                log.error(
                    "Se interrumpió la copia de %s (%s). Lo que falta se copiará la próxima vez que la conectes.",
                    ruta.name, e,
                )
                if parcial is not None:
                    parcial.unlink(missing_ok=True)
                completo = False
                break
        dias = self.cfg.get("borrar_tras_dias", 0)
        if dias and completo:
            self.borrar_antiguos(audios, ya_copiados, dias)
        return nuevos

    def borrar_antiguos(self, audios: list[Path], ya_copiados: set[str], dias: float,
                        ahora: float | None = None) -> list[Path]:
        """Borra de la grabadora las grabaciones con más de `dias` que ya se copiaron en otra conexión."""
        ahora = ahora or time.time()
        borrados = []
        for ruta in audios:
            try:
                if self._clave(ruta) in ya_copiados and ahora - ruta.stat().st_mtime >= dias * 86400:
                    ruta.unlink()
                    borrados.append(ruta)
            except OSError as e:
                log.warning("No se pudo borrar %s de la grabadora: %s", ruta.name, e)
        if borrados:
            log.info("Borradas de la grabadora %d grabación(es) de hace más de %g días (ya estaban copiadas).",
                     len(borrados), dias)
        return borrados


def vigilar_conexiones(
    importador: Importador,
    intervalo: float,
    detener: threading.Event,
    al_importar: Callable[[list[Path]], None] | None = None,
) -> None:
    """Revisa cada `intervalo` segundos si se conectó la grabadora; al conectarla, copia lo nuevo."""
    conectadas: set[Path] = set()
    while not detener.is_set():
        try:
            actuales = set(importador.buscar())
        except Exception:
            log.exception("No se pudieron revisar las unidades conectadas")
            actuales = conectadas
        for raiz in sorted(actuales - conectadas):
            log.info("Grabadora conectada en %s. Buscando audios nuevos...", raiz)
            try:
                nuevos = importador.importar(raiz)
            except Exception:
                log.exception("Error importando desde %s", raiz)
                continue
            if nuevos:
                log.info("%d audio(s) nuevo(s) copiado(s). Ya puedes desconectar la grabadora.", len(nuevos))
            else:
                log.info("No hay audios nuevos en la grabadora.")
            if al_importar:
                al_importar(nuevos)
        conectadas = actuales
        detener.wait(intervalo)
