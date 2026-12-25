"""Resumen semanal del segundo cerebro: una nota por semana en la bóveda de Obsidian.

Se genera solo cuando la semana termina (domingo a la hora de cierre) y se regenera si después
llegan más grabaciones de esa semana (p. ej. al importar la grabadora el lunes).
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections import defaultdict
from datetime import date, datetime, timedelta

from . import obsidian
from .resumir import chat

log = logging.getLogger("transcriptor")
_cerrojo = threading.Lock()

SISTEMA = """Eres el segundo cerebro de una persona. Te doy las notas de las grabaciones de una \
semana (reuniones, conversaciones, notas de voz): sus resúmenes, decisiones y tareas. Escribe el \
resumen de la semana en español, claro y breve (lo va a leer en el celular).

Responde SOLO en Markdown con esta estructura exacta:

## En pocas palabras
De 3 a 5 frases con lo esencial de la semana.

## Lo más importante
De 3 a 10 viñetas, de lo más a lo menos importante. Al final de cada una, el enlace a la nota \
de donde sale: [[nombre exacto de la nota]].

## Decisiones
Viñetas con las decisiones tomadas y su enlace. Escribe "Ninguna" si no hubo.

## Personas
Una viñeta por persona: [[Nombre]]: de qué se habló con ella o qué dijo. Usa los nombres exactos \
de la lista de personas. Omite la sección si no hay personas.

## Temas
Una viñeta por tema: [[Tema]]: en qué quedó. Usa los nombres exactos de la lista de temas.

## Para la próxima semana
Viñetas con seguimientos, plazos que vencen o preguntas que quedaron abiertas. Escribe "Nada \
en particular" si no hay.

No uses casillas "- [ ]" (las tareas se listan aparte) ni títulos de nivel 1 o 3. No inventes \
nada que no esté en las notas."""


def lunes_de(d: date) -> date:
    return d - timedelta(days=d.weekday())


def id_semana(lunes: date) -> str:
    anio, semana, _ = lunes.isocalendar()
    return f"{anio}-W{semana:02d}"


def titulo_semana(lunes: date) -> str:
    domingo = lunes + timedelta(days=6)
    meses = obsidian._MESES
    if lunes.year != domingo.year:
        return (f"Semana del {lunes.day} de {meses[lunes.month - 1]} de {lunes.year} "
                f"al {domingo.day} de {meses[domingo.month - 1]} de {domingo.year}")
    if lunes.month != domingo.month:
        return f"Semana del {lunes.day} de {meses[lunes.month - 1]} al {domingo.day} de {meses[domingo.month - 1]} de {domingo.year}"
    return f"Semana del {lunes.day} al {domingo.day} de {meses[domingo.month - 1]} de {domingo.year}"


def _sin_transcripcion(texto: str) -> str:
    """Lo que necesita el modelo: propiedades y resumen, sin la transcripción ni el mapa conceptual."""
    texto = texto.split("\n## Transcripción", 1)[0]
    texto = re.sub(r"\n## Mapa conceptual\s*\n```mermaid.*?```", "", texto, flags=re.S)
    return re.sub(r"\n(archivos|origen|tags):.*?(?=\n\w+:|\n---)", "", texto, flags=re.S).strip()


def _lista(texto: str, clave: str) -> list[str]:
    m = re.search(rf"^{clave}:\s*\n((?:  - .*\n)+)", texto, re.M)
    return re.findall(r'\[\[(.+?)\]\]', m.group(1)) if m else []


class Semanal:
    def __init__(self, procesador):
        self.p = procesador
        self.bov = procesador.boveda()
        if self.bov:
            cfg = procesador.config["obsidian"]
            self.carpeta = self.bov.raiz / cfg.get("carpeta_semanas", "Semanas")
            self.hora_cierre = cfg.get("hora_cierre_semana", 20)

    def _por_semana(self) -> dict[date, list[dict]]:
        semanas: dict[date, list[dict]] = defaultdict(list)
        for n in self.bov._leer_notas():
            if n["nombre"] == obsidian.ESTADO_TRABAJO:
                continue  # cambia de fecha cada día: haría regenerar semanas ya cerradas
            semanas[lunes_de(n["fecha"].date())].append(n)
        for notas in semanas.values():
            notas.sort(key=lambda n: n["fecha"])
        return semanas

    def cerrada(self, lunes: date, ahora: datetime | None = None) -> bool:
        cierre = datetime.combine(lunes + timedelta(days=6), datetime.min.time()) + timedelta(hours=self.hora_cierre)
        return (ahora or datetime.now()) >= cierre

    @staticmethod
    def huella(notas: list[dict]) -> str:
        return hashlib.sha1("|".join(sorted(n["nombre"] for n in notas)).encode()).hexdigest()[:12]

    def _huella_guardada(self, lunes: date) -> str | None:
        ruta = self.carpeta / f"{id_semana(lunes)}.md"
        if not ruta.exists():
            return None
        m = re.search(r"^huella: (\w+)", ruta.read_text(encoding="utf-8"), re.M)
        return m.group(1) if m else ""

    def revisar(self, ahora: datetime | None = None) -> list[str]:
        """Genera las semanas cerradas que no tienen nota o que recibieron grabaciones nuevas."""
        if not self.bov:
            return []
        hechas = []
        with _cerrojo:
            for lunes, notas in sorted(self._por_semana().items()):
                guardada = self._huella_guardada(lunes)
                if self.cerrada(lunes, ahora) and guardada != self.huella(notas):
                    try:
                        ruta = self.escribir(lunes, notas)
                        hechas.append(ruta.stem)
                        if guardada is None:  # semana nueva (no cada vez que se actualiza)
                            self.p.avisar("📅 Resumen de la semana", titulo_semana(lunes), ruta, tipo="semana")
                    except Exception:
                        log.exception("No se pudo generar el resumen de la semana %s", id_semana(lunes))
        return hechas

    def generar(self, dia: date):
        """Genera ya la semana que contiene `dia` (aunque no haya terminado)."""
        if not self.bov:
            return None
        with _cerrojo:
            lunes = lunes_de(dia)
            notas = self._por_semana().get(lunes, [])
            return self.escribir(lunes, notas) if notas else None

    def escribir(self, lunes: date, notas: list[dict]):
        semana = id_semana(lunes)
        log.info("Resumen de la semana %s (%d grabaciones) ...", semana, len(notas))
        personas = sorted({p for n in notas for p in _lista(n["texto"], "personas")})
        temas = sorted({x for n in notas for x in _lista(n["texto"], "temas")})
        bloques = [f'<nota nombre="{n["nombre"]}">\n{_sin_transcripcion(n["texto"])}\n</nota>' for n in notas]
        usuario = (f"{titulo_semana(lunes)}\nPersonas: {'; '.join(personas) or 'ninguna'}\n"
                   f"Temas: {'; '.join(temas) or 'ninguno'}\n\n" + "\n\n".join(bloques))
        cuerpo = chat(self.p.config["resumen"], SISTEMA, usuario, self.p.cliente_claude, 6000, "medium")
        cuerpo = re.sub(r"^#{1}\s.*\n?", "", cuerpo.strip(), flags=re.M)          # sin título propio
        cuerpo = re.sub(r"^###+\s*(.+)$", r"**\1**", cuerpo, flags=re.M)           # sin ### (son de las tareas)
        cuerpo = re.sub(r"^(\s*[-*]) \[[ xX]\] ", r"\1 ", cuerpo, flags=re.M)      # sin casillas

        ruta = self.carpeta / f"{semana}.md"
        domingo = lunes + timedelta(days=6)
        anterior, siguiente = id_semana(lunes - timedelta(days=7)), id_semana(lunes + timedelta(days=7))
        nav = [f"[[{anterior}|← {anterior}]]"] if (self.carpeta / f"{anterior}.md").exists() else []
        if (self.carpeta / f"{siguiente}.md").exists():
            nav.append(f"[[{siguiente}|{siguiente} →]]")

        partes = [
            f"---\ntipo: semana\nsemana: {semana}\ndesde: {lunes.isoformat()}\nhasta: {domingo.isoformat()}\n"
            f"grabaciones: {len(notas)}\nhuella: {self.huella(notas)}\n{obsidian.GENERADO}\n"
            f"tags:\n  - semana\n---\n# {titulo_semana(lunes)}",
        ]
        if nav:
            partes.append(" · ".join(nav))
        partes.append(cuerpo)

        partes.append(obsidian.bloque_pendientes(notas))

        por_dia: dict[date, list[dict]] = defaultdict(list)
        for n in notas:
            por_dia[n["fecha"].date()].append(n)
        lineas = []
        for dia in sorted(por_dia):
            lineas.append(f"- [[{dia.isoformat()}|{obsidian.dia_largo(dia)}]]")
            for n in por_dia[dia]:
                dur = f" ({n['duracion']})" if n["duracion"] else ""
                lineas.append(f"    - {n['fecha']:%H:%M} [[{n['nombre']}|{n['titulo']}]]{dur}")
        partes.append("## Grabaciones\n\n" + "\n".join(lineas))
        partes.append(f"{obsidian.MIS_NOTAS}\n\n{obsidian.mis_notas_de(ruta)}".rstrip())

        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text("\n\n".join(partes) + "\n", encoding="utf-8")
        self._enlazar_anterior(anterior, semana)
        return ruta

    def _enlazar_anterior(self, anterior: str, semana: str) -> None:
        """La semana anterior gana el enlace "→" a esta (sin volver a llamar al modelo)."""
        ruta = self.carpeta / f"{anterior}.md"
        if not ruta.exists():
            return
        texto = ruta.read_text(encoding="utf-8")
        enlace = f"[[{semana}|{semana} →]]"
        if enlace in texto:
            return
        m = re.search(r"^(# .+\n\n)(\[\[[^\n]*\]\]\n\n)?", texto, re.M)
        if not m:
            return
        nav = (m.group(2) or "").strip()
        nav = f"{nav} · {enlace}" if nav else enlace
        ruta.write_text(texto[: m.start()] + m.group(1) + nav + "\n\n" + texto[m.end():], encoding="utf-8")
