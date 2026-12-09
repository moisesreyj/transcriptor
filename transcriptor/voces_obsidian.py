"""Poner nombre a las voces desde Obsidian (también desde el celular).

La nota "Voces por nombrar" lista cada voz sin nombre con un audio corto para escucharla y una
línea "Nombre:". Lo que el usuario escribe ahí se aplica igual que con el comando `etiquetar`.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import threading
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING

from . import hablantes as hb
from . import obsidian, salida
from .resumir import _mmss

if TYPE_CHECKING:
    from .proceso import Procesador

log = logging.getLogger("transcriptor")
_cerrojo = threading.RLock()
_SI = {"si", "sí", "ok", "s", "yes", "correcto", "es"}
_VOZ = re.compile(r"^#### (HABLANTE_\d+)\b")
_NOMBRE = re.compile(r"^\s*\**Nombre\**\s*:\**\s*(.*?)\s*$", re.I)
_UNIR = re.compile(r"^\s*[-*]?\s*\**Unir\**\s*:\**\s*(.+?)\s*(?:->|→|=>|>)\s*(.+?)\s*$", re.I)
UNIR = "## Unir personas"
MAX_HECHAS = 5


def leer_uniones(texto: str) -> list[tuple[str, str]]:
    """[(viejo, nuevo)] de las líneas "Unir: viejo -> nuevo" de la nota."""
    return [(m.group(1).strip(" *[]"), m.group(2).strip(" *[]")) for linea in texto.splitlines()
            if (m := _UNIR.match(linea))]


def _clave(texto: str) -> str:
    sin_tildes = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", sin_tildes).strip().lower()


def leer_respuestas(texto: str) -> dict[tuple[str, str], str]:
    """{(grabación, HABLANTE_N): lo escrito en "Nombre:"} de la nota de voces."""
    res, grabacion, voz = {}, None, None
    for linea in texto.splitlines():
        if linea.startswith("### "):
            m = re.search(r"\[\[([^\]|#]+)", linea)
            grabacion, voz = (m.group(1) if m else linea[4:].strip()), None
        elif linea.startswith("## "):
            grabacion = voz = None
        elif m := _VOZ.match(linea):
            voz = m.group(1)
        elif grabacion and voz and (m := _NOMBRE.match(linea)):
            if m.group(1):
                res[(grabacion, voz)] = m.group(1)
            voz = None
    return res


class VocesObsidian:
    def __init__(self, procesador: Procesador):
        self.p = procesador
        self.bov = procesador.boveda()
        cfg = procesador.config["obsidian"]
        if self.bov:
            self.nota = self.bov.raiz / f'{cfg.get("nota_voces", "Voces por nombrar")}.md'
            self.audios = self.bov.raiz / cfg.get("carpeta_voces", "Voces")

    def _grabaciones(self) -> dict[str, Path]:
        """Nombre de la nota (o de la carpeta) → carpeta de salida."""
        res = {}
        if not self.p.salida.exists():
            return res
        for c in self.p.salida.iterdir():
            if not c.is_dir():
                continue
            res[c.name] = c
            reg = c / "obsidian.json"
            if reg.exists():
                res[Path(json.loads(reg.read_text(encoding="utf-8"))["nota"]).stem] = c
        return res

    def sincronizar(self) -> None:
        """Aplica los nombres escritos en Obsidian y regenera la nota de voces."""
        if not self.bov:
            return
        with _cerrojo:
            self._aplicar()
            self._unir()
            self.escribir()

    @property
    def _ruta_uniones(self) -> Path:
        return self.p.salida / ".uniones.json"

    def _hechas(self) -> list[str]:
        try:
            return json.loads(self._ruta_uniones.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def _unir(self) -> None:
        """Aplica las líneas "Unir: viejo -> nuevo" (la misma persona con dos nombres)."""
        if not self.nota.exists():
            return
        uniones = leer_uniones(self.nota.read_text(encoding="utf-8"))
        if not uniones:
            return
        hechas = self._hechas()
        for viejo, nuevo in uniones:
            conocidas = {_clave(n): n for n in self.p.biblioteca().personas}
            for c in self.p.salida.iterdir() if self.p.salida.exists() else []:
                info = hb.leer_info(c) if c.is_dir() else None
                for h in (info or {}).get("hablantes", {}).values():
                    if h.get("nombre"):
                        conocidas.setdefault(_clave(h["nombre"]), h["nombre"])
            original = conocidas.get(_clave(viejo))
            escrito = obsidian.nombre_valido(nuevo)
            # "MAMÁ -> Mamá": el mismo nombre con otra escritura es cambiarle el nombre, tal cual se escribió
            destino = escrito if _clave(nuevo) == _clave(viejo) else (conocidas.get(_clave(nuevo)) or escrito)
            if not original:
                hechas.append(f"⚠️ No hay nadie llamado «{viejo}».")
            elif not destino or original == destino:
                hechas.append(f"⚠️ «{viejo}» y «{nuevo}» ya son la misma persona.")
            else:
                try:
                    carpetas = self.p.unir_personas(original, destino)
                    hechas.append(f"✅ {original} → {destino} ({len(carpetas)} grabación(es)).")
                    log.info("Personas unidas desde Obsidian: %s → %s", original, destino)
                except Exception as e:
                    log.exception("No se pudo unir %s con %s", original, destino)
                    hechas.append(f"⚠️ No se pudo unir «{viejo}» con «{nuevo}»: {e}")
        self._ruta_uniones.parent.mkdir(parents=True, exist_ok=True)
        self._ruta_uniones.write_text(json.dumps(hechas[-MAX_HECHAS:], ensure_ascii=False), encoding="utf-8")

    def _aplicar(self) -> None:
        if not self.nota.exists():
            return
        respuestas = leer_respuestas(self.nota.read_text(encoding="utf-8"))
        if not respuestas:
            return
        grabaciones = self._grabaciones()
        conocidas = {_clave(n): n for n in self.p.biblioteca().personas}
        por_carpeta: dict[Path, dict[str, str]] = {}
        for (grabacion, voz), texto in respuestas.items():
            carpeta = grabaciones.get(grabacion)
            if carpeta is None:
                continue
            if _clave(texto) in _SI:
                texto = ""  # aceptar la sugerencia (como Enter en `etiquetar`)
                info = hb.leer_info(carpeta) or {"hablantes": {}}
                if not info["hablantes"].get(voz, {}).get("nombre"):
                    continue
            elif texto != "-":
                texto = conocidas.get(_clave(texto), obsidian.nombre_valido(texto))
                if not texto:
                    continue
            por_carpeta.setdefault(carpeta, {})[voz] = texto
        for carpeta, nombres in por_carpeta.items():
            try:
                if self.p.etiquetar(carpeta, mostrar=log.debug, respuestas=nombres):
                    log.info("Voces nombradas desde Obsidian en %s: %s", carpeta.name,
                             ", ".join(f"{k} = {v or 'sugerencia'}" for k, v in nombres.items()))
            except Exception:
                log.exception("No se pudieron aplicar los nombres de %s", carpeta.name)

    def escribir(self) -> None:
        """Regenera la nota con las voces pendientes; conserva lo ya escrito y no aplicado."""
        if not self.bov:
            return
        with _cerrojo:
            self._escribir()

    def _escribir(self) -> None:
        previas = leer_respuestas(self.nota.read_text(encoding="utf-8")) if self.nota.exists() else {}
        conocidas = sorted(self.p.biblioteca().personas)
        partes = [
            "---\ntipo: voces\n" + obsidian.GENERADO + "\n---\n# Voces por nombrar",
            "Escucha cada voz y escribe quién es después de **Nombre:**. Escribe **sí** para aceptar "
            "la sugerencia o **-** para ignorar la voz (TV, ruido). En menos de un minuto se aplica: "
            "la grabación se actualiza con los nombres y la voz se reconocerá sola la próxima vez.",
        ]
        if conocidas:
            partes.append("Personas conocidas: " + ", ".join(conocidas))
        vigentes: set[Path] = set()
        grabaciones = {c: n for n, c in self._grabaciones().items() if n != c.name}
        carpetas = self.p.carpetas_pendientes()
        for carpeta in sorted(carpetas, key=lambda c: c.name, reverse=True):
            info, t = hb.leer_info(carpeta), salida.cargar_transcripcion(carpeta)
            if not info or t is None:
                continue
            nota = grabaciones.get(carpeta)
            clave = nota or carpeta.name
            bloque = [f"### [[{nota}]]" if nota else f"### {carpeta.name}"]
            for etq in hb.pendientes(info):
                h = info["hablantes"][etq]
                segs = sorted((s for s in t.segmentos if s.hablante == etq), key=lambda s: s.fin - s.inicio,
                              reverse=True)
                total = sum(s.fin - s.inicio for s in segs)
                n = len(segs)
                voz = [f"#### {etq} · {n} {'intervención' if n == 1 else 'intervenciones'}, {_mmss(total)} hablando"]
                if h.get("nombre") and h.get("similitud") is not None:
                    voz.append(f"¿Es **{h['nombre']}**? ({h['similitud']:.0%})")
                muestra = carpeta / "muestras" / f"{etq}.wav"
                if muestra.exists():
                    copia = self.audios / carpeta.name / muestra.name
                    if not copia.exists() or copia.stat().st_size != muestra.stat().st_size:
                        copia.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(muestra, copia)
                    vigentes.add(copia)
                    voz.append(f"![[{copia.relative_to(self.bov.raiz).as_posix()}]]")
                for s in segs[:2]:
                    texto = s.texto if len(s.texto) <= 160 else s.texto[:157] + "..."
                    voz.append(f"> [{_mmss(s.inicio)}] {texto}")
                voz.append(f"Nombre: {previas.get((clave, etq), '')}".rstrip())
                bloque.append("\n".join(voz))
            partes.append("\n\n".join(bloque))
        if not carpetas:
            partes.append("No hay voces por nombrar.")
        unir = [UNIR, "¿Alguien quedó con dos nombres? Escribe abajo, p. ej. **Unir: Juan -> Juan Pérez**. "
                      "En menos de un minuto quedan como una sola persona: voz, grabaciones, resúmenes y fichas.",
                "Unir: "]
        hechas = self._hechas()
        if hechas:
            unir.append("Últimas uniones:\n" + "\n".join(f"- {h}" for h in reversed(hechas)))
        partes.append("\n\n".join(unir))
        partes.append(f"{obsidian.MIS_NOTAS}\n\n{obsidian.mis_notas_de(self.nota)}".rstrip())
        obsidian._escribir_si_cambia(self.nota, "\n\n".join(partes) + "\n")

        # Audios de voces que ya tienen nombre: ya no hacen falta en la bóveda
        if self.audios.is_dir():
            for wav in self.audios.rglob("*.wav"):
                if wav not in vigentes:
                    wav.unlink()
            for d in sorted(self.audios.iterdir(), reverse=True):
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
