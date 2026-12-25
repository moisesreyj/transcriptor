"""Buscar en las transcripciones desde Obsidian (también desde el celular): la nota "Buscar".

El usuario escribe "Buscar: palabras" y el PC lista los momentos exactos (grabación, minuto y
quién hablaba) donde se dijeron todas esas palabras. Es una búsqueda de texto: es instantánea,
no gasta en el modelo y no distingue tildes ni mayúsculas. Entre comillas busca la frase exacta.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from . import obsidian, salida
from .resumir import _mmss

log = logging.getLogger("transcriptor")
_cerrojo = threading.Lock()

RESULTADOS = "## Resultados"
_BUSCAR = re.compile(r"^\s*\**Buscar\**\s*:\**\s*(.*?)\s*$", re.I)
_FECHA = re.compile(r"^(\d{4})-(\d{2})-(\d{2})_(\d{2})(\d{2})")
MAX_RESULTADOS = 30
MAX_BUSQUEDAS = 5  # búsquedas anteriores que se conservan en la nota
CONTEXTO = 220     # caracteres máximos de cada fragmento

AYUDA = ("Escribe una o varias palabras después de **Buscar:** y deja de escribir. En menos de un minuto "
         "aparecen abajo los momentos exactos de tus grabaciones donde se dijeron. No importan tildes ni "
         "mayúsculas; entre comillas busca la frase exacta (\"plan de pagos\").")


def _plano(texto: str) -> str:
    """Minúsculas sin tildes, letra por letra (misma longitud: sirve para resaltar en el original)."""
    return "".join((unicodedata.normalize("NFKD", c)[:1] or c).lower() for c in texto)


def terminos(consulta: str) -> list[str]:
    """Frases entre comillas y palabras sueltas, ya normalizadas."""
    frases = re.findall(r'["“”«»]([^"“”«»]+)["“”«»]', consulta)
    resto = re.sub(r'["“”«»][^"“”«»]+["“”«»]', " ", consulta)
    return [t for t in (_plano(x.strip()) for x in [*frases, *resto.split()]) if t]


def busquedas_de(texto: str) -> list[str]:
    arriba = texto.split(f"\n{RESULTADOS}", 1)[0]
    return [m.group(1) for linea in arriba.splitlines() if (m := _BUSCAR.match(linea)) and m.group(1)]


def _resaltar(texto: str, terms: list[str]) -> str:
    plano = _plano(texto)
    marcas = [False] * len(texto)
    for t in terms:
        for m in re.finditer(re.escape(t), plano):
            for i in range(m.start(), m.end()):
                marcas[i] = True
    res, dentro = [], False
    for c, marca in zip(texto, marcas):
        if marca != dentro:
            res.append("**")
            dentro = marca
        res.append(c)
    if dentro:
        res.append("**")
    return "".join(res)


def _recortar(texto: str, terms: list[str]) -> str:
    """Fragmento alrededor de la primera coincidencia si el segmento es largo."""
    if len(texto) <= CONTEXTO:
        return texto
    plano = _plano(texto)
    pos = min((p for t in terms if (p := plano.find(t)) >= 0), default=0)
    inicio = max(0, pos - CONTEXTO // 3)
    fin = min(len(texto), inicio + CONTEXTO)
    return ("…" if inicio else "") + texto[inicio:fin].strip() + ("…" if fin < len(texto) else "")


class Buscar:
    def __init__(self, procesador):
        self.p = procesador
        self.bov = procesador.boveda()
        if self.bov:
            cfg = procesador.config["obsidian"]
            self.nota = self.bov.raiz / f'{cfg.get("nota_buscar", "Buscar")}.md'
            self.espera = cfg.get("espera_pregunta", 30)

    def _grabaciones(self):
        """(carpeta, nombre de la nota o None, fecha) de la más reciente a la más antigua."""
        if not self.p.salida.exists():
            return
        for carpeta in sorted(self.p.salida.iterdir(), key=lambda c: c.name, reverse=True):
            if not (carpeta / "transcripcion.json").exists():
                continue
            nota = None
            try:
                nota = Path(json.loads((carpeta / "obsidian.json").read_text(encoding="utf-8"))["nota"]).stem
            except (OSError, ValueError, KeyError):
                pass
            m = _FECHA.match(carpeta.name)
            fecha = datetime(*map(int, m.groups())) if m else None
            yield carpeta, nota, fecha

    def buscar(self, consulta: str, solo: set[str] | None = None) -> tuple[list[str], int]:
        """Líneas de resultado (máximo MAX_RESULTADOS) y el total de coincidencias.
        Con ``solo``, busca únicamente en las grabaciones de esas notas."""
        terms = terminos(consulta)
        if not terms:
            return [], 0
        lineas, total = [], 0
        for carpeta, nota, fecha in self._grabaciones():
            if solo is not None and nota not in solo:
                continue
            t = salida.cargar_transcripcion(carpeta)
            if t is None:
                continue
            for s in t.segmentos:
                plano = _plano(s.texto)
                if not all(x in plano for x in terms):
                    continue
                total += 1
                if len(lineas) >= MAX_RESULTADOS:
                    continue
                cuando = (f"{fecha.day} {obsidian._MESES[fecha.month - 1][:3]} {fecha.year} {fecha:%H:%M}"
                          if fecha else carpeta.name)
                donde = f"[[{nota}|{cuando}]]" if nota else cuando
                quien = t.hablantes.get(s.hablante, s.hablante) if s.hablante else ""
                frase = _resaltar(_recortar(s.texto.strip(), terms), terms)
                lineas.append(f"- {donde} · **{_mmss(s.inicio)}**{f' · {quien}' if quien else ''}: {frase}")
        return lineas, total

    def _escribir(self, previas: str, nuevas: list[str] = (), abiertas: list[str] = ()) -> None:
        entrada = "\n".join(f"Buscar: {x}" for x in abiertas) or "Buscar:"
        partes = ["---\ntipo: buscar\n" + obsidian.GENERADO + "\n---\n# Buscar", AYUDA, entrada, RESULTADOS]
        bloques = [*nuevas, *[b for b in re.split(r"\n(?=### )", previas.strip()) if b.strip()]]
        if bloques:
            partes.append("\n\n".join(b.strip() for b in bloques[:MAX_BUSQUEDAS]))
        obsidian._escribir_si_cambia(self.nota, "\n\n".join(partes) + "\n")

    def revisar(self) -> int:
        """Hace las búsquedas nuevas escritas en la nota. Devuelve cuántas hizo."""
        if not self.bov:
            return 0
        with _cerrojo:
            if not self.nota.exists():
                self._escribir("")
                return 0
            if self.espera and time.time() - self.nota.stat().st_mtime < self.espera:
                return 0  # quizá todavía está escribiendo (o sincronizando desde el celular)
            texto = self.nota.read_text(encoding="utf-8")
            consultas = busquedas_de(texto)
            if not consultas:
                return 0
            previas = texto.split(f"\n{RESULTADOS}\n", 1)[1] if f"\n{RESULTADOS}\n" in texto else ""
            nuevas = []
            for consulta in consultas:
                lineas, total = self.buscar(consulta)
                log.info("Búsqueda en las grabaciones: %s (%d)", consulta, total)
                cabeza = f"### 🔎 {consulta} · {total} {'momento' if total == 1 else 'momentos'}"
                if total > len(lineas):
                    cabeza += f" (los {len(lineas)} más recientes)"
                cuerpo = "\n".join(lineas) if lineas else "No se dijo en ninguna grabación."
                nuevas.insert(0, f"{cabeza}\n*{datetime.now():%Y-%m-%d %H:%M}*\n\n{cuerpo}")
            self._escribir(previas, nuevas)
            return len(consultas)
