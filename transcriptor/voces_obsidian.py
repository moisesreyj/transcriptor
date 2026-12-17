"""Poner nombre a las voces desde Obsidian (también desde el celular).

La nota "Voces por nombrar" lista cada voz sin nombre con un audio corto para escucharla y una
línea "Nombre:". Lo que el usuario escribe ahí se aplica igual que con el comando `etiquetar`.

La app de Android las muestra de una en una ("Clasificar voces"). El PC le deja la lista en
``<bóveda>/.avisos/voces.json`` y ella responde en ``<entrada>/<celular>/voces/respuestas.json``.
Cada archivo lo escribe un solo equipo: así Syncthing nunca crea copias en conflicto.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import threading
import time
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
ESPERA_CELULAR = 180  # segundos sin respuestas nuevas antes de rehacer una grabación clasificada a medias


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
            self._aplicar_celular()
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

    # --- la app de Android ---
    @property
    def _ruta_celular(self) -> Path:
        return self.p.salida / ".voces_celular.json"  # hora de la última respuesta aplicada a cada voz

    def respuestas_celular(self) -> dict[str, dict]:
        """{"grabación/HABLANTE_N": {"nombre": ..., "ts": ms}} de lo clasificado en la app."""
        res: dict[str, dict] = {}
        entrada = Path(self.p.config["carpeta_entrada"])
        for ruta in entrada.rglob("respuestas.json") if entrada.is_dir() else []:
            if ruta.parent.name != "voces" or any(x.startswith(".") for x in ruta.relative_to(entrada).parts):
                continue
            try:
                for clave, r in json.loads(ruta.read_text(encoding="utf-8"))["respuestas"].items():
                    nombre, ts = str(r["nombre"]).strip(), int(r["ts"])
                    if nombre and ts > res.get(clave, {}).get("ts", 0):
                        res[clave] = {"nombre": nombre, "ts": ts}
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue  # a medio sincronizar: se lee en la próxima vuelta
        return res

    def _aplicar_celular(self) -> None:
        """Aplica lo clasificado en la app, también las correcciones de voces que ya tenían nombre."""
        respuestas = self.respuestas_celular()
        if not respuestas:
            return
        try:
            aplicadas = json.loads(self._ruta_celular.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            aplicadas = {}
        por_carpeta: dict[str, dict[str, dict]] = {}
        for clave, r in respuestas.items():
            nombre_carpeta, _, voz = clave.rpartition("/")
            por_carpeta.setdefault(nombre_carpeta, {})[voz] = r
        carpetas = {c.name: c for c in self.p.salida.iterdir() if c.is_dir()} if self.p.salida.exists() else {}
        for nombre_carpeta, voces in por_carpeta.items():
            carpeta = carpetas.get(nombre_carpeta)
            info = hb.leer_info(carpeta) if carpeta else None
            if not info:
                continue
            faltan = hb.pendientes(info)
            nuevas = {v: r for v, r in voces.items() if v in info["hablantes"]
                      and (v in faltan or r["ts"] > aplicadas.get(f"{nombre_carpeta}/{v}", 0))}
            if not nuevas:
                continue
            # Cada cambio rehace el resumen: se espera a que termine con las voces de la grabación
            reciente = time.time() - max(r["ts"] for r in nuevas.values()) / 1000 < ESPERA_CELULAR
            if reciente and any(v not in nuevas for v in faltan):
                continue
            conocidas = {_clave(n): n for n in self.p.biblioteca().personas}
            nombres = {}
            for v, r in nuevas.items():
                texto = r["nombre"]
                nombres[v] = "-" if texto == "-" else conocidas.get(_clave(texto), obsidian.nombre_valido(texto))
            nombres = {v: n for v, n in nombres.items() if n}
            try:
                if self.p.etiquetar(carpeta, mostrar=log.debug, todos=True, respuestas=nombres):
                    log.info("Voces clasificadas en el celular en %s: %s", nombre_carpeta,
                             ", ".join(f"{k} = {v}" for k, v in nombres.items()))
            except Exception:
                log.exception("No se pudieron aplicar los nombres de %s", nombre_carpeta)
                if set(hb.pendientes(hb.leer_info(carpeta) or {"hablantes": {}})) & set(nombres):
                    continue  # no alcanzó a guardarlos: se reintenta
            aplicadas.update({f"{nombre_carpeta}/{v}": r["ts"] for v, r in nuevas.items()})
            self._ruta_celular.write_text(json.dumps(aplicadas), encoding="utf-8")

    def _escribir_cola(self, voces: list[dict]) -> None:
        """Lista de voces por clasificar para la app; las personas más frecuentes van primero."""
        personas = self.p.biblioteca().personas
        orden = sorted(personas, key=lambda n: (-len(personas[n]), _clave(n)))
        ruta = self.bov.raiz / ".avisos" / "voces.json"
        ruta.parent.mkdir(parents=True, exist_ok=True)
        obsidian._escribir_si_cambia(ruta, json.dumps({"personas": orden, "voces": voces}, ensure_ascii=False, indent=1))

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
            "En el celular es más cómodo con la app **Grabadora → Clasificar voces**: una por una, con botones.",
        ]
        if conocidas:
            partes.append("Personas conocidas: " + ", ".join(conocidas))
        vigentes: set[Path] = set()
        cola: list[dict] = []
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
                item = {"id": f"{carpeta.name}/{etq}", "grabacion": nota or carpeta.name, "voz": etq,
                        "intervenciones": n, "hablando": _mmss(total), "sugerencia": "", "similitud": 0, "audio": "",
                        "frases": [{"cuando": _mmss(s.inicio), "texto": s.texto[:300]} for s in segs[:3]]}
                cola.append(item)
                if h.get("nombre") and h.get("similitud") is not None:
                    item.update(sugerencia=h["nombre"], similitud=round(h["similitud"] * 100))
                    voz.append(f"¿Es **{h['nombre']}**? ({h['similitud']:.0%})")
                muestra = carpeta / "muestras" / f"{etq}.wav"
                if muestra.exists():
                    copia = self.audios / carpeta.name / muestra.name
                    if not copia.exists() or copia.stat().st_size != muestra.stat().st_size:
                        copia.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(muestra, copia)
                    vigentes.add(copia)
                    item["audio"] = copia.relative_to(self.bov.raiz).as_posix()
                    voz.append(f"![[{item['audio']}]]")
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

        self._escribir_cola(cola)

        # Audios de voces que ya tienen nombre: ya no hacen falta en la bóveda
        if self.audios.is_dir():
            for wav in self.audios.rglob("*.wav"):
                if wav not in vigentes:
                    wav.unlink()
            for d in sorted(self.audios.iterdir(), reverse=True):
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
