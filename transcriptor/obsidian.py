"""Segundo cerebro: cada grabación se vuelve una nota de Obsidian enlazada a personas y temas.

La bóveda es una carpeta normal con archivos .md; ábrela en Obsidian con "Abrir carpeta como bóveda".
"""
from __future__ import annotations

import json
import re
import threading
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from . import salida
from .resumir import _mmss
from .transcribir import Transcripcion

MIS_NOTAS = "## Mis notas"
TAREAS = "## Tareas y pendientes"
GENERADO = "generado: transcriptor"
_TAREA = re.compile(r"^\s*[-*] \[([ xX])\] (.+?)\s*$")
_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.S)
_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre"]
_cerrojo_indices = threading.Lock()
_INVALIDOS = re.compile(r'[\\/:*?"<>|#^\[\]]')
_VACIOS = {"", "ninguna", "ninguno", "n/a", "no aplica", "-"}
_FECHA_TAREA = re.compile(r"📅\s*(\d{4}-\d{2}-\d{2})")
# En Pendientes, las tareas con fecha llevan al final de dónde vienen: "· desde [[nota|6 dic]]"
_DESDE = re.compile(r"\s+· desde \[\[([^\]|#]+)(?:\|[^\]]*)?\]\]$")
PERSONAL = "nota personal"
TRABAJO = "trabajo"  # notas que envía el PC del trabajo (trabajo.py)
ESTADO_TRABAJO = "Estado del trabajo"  # siempre la situación actual: no pertenece a un día ni a una semana
MAX_PERSONAL = 20 * 60  # una sola voz y hasta 20 min: nota personal (si el modelo no dijo el tipo)


def fecha_tarea(texto: str) -> date | None:
    """Fecha de una tarea escrita como "📅 2026-12-15" (el formato de Obsidian Tasks)."""
    m = _FECHA_TAREA.search(texto)
    try:
        return date.fromisoformat(m.group(1)) if m else None
    except ValueError:
        return None


def clase_de(markdown: str) -> str:
    """Tipo de grabación que puso el modelo en "## Etiquetas" ("Tipo: nota personal", "reunión"...)."""
    m = re.search(r"^## Etiquetas[ \t]*\n(.*?)(?=^## |\Z)", markdown, re.S | re.M)
    for linea in (m.group(1).splitlines() if m else []):
        clave, _, valor = linea.partition(":")
        if clave.strip(" -*").lower() == "tipo":
            valor = valor.strip(" '\"*_`.").lower()
            if "personal" in valor or "nota de voz" in valor:
                return PERSONAL
            return nombre_valido(valor)[:40]
    return ""


def seccion(texto: str, titulo: str) -> str:
    """Contenido de una sección "## titulo" de una nota (sin el título)."""
    m = re.search(rf"^## {re.escape(titulo)}[ \t]*\n(.*?)(?=^## |\Z)", texto, re.S | re.M)
    return m.group(1).strip() if m else ""


def nombre_valido(texto: str) -> str:
    """Nombre usable como archivo y como enlace [[...]] de Obsidian."""
    return re.sub(r"\s+", " ", _INVALIDOS.sub("", texto)).strip(" .")[:120]


def _items(valor: str) -> list[str]:
    partes = valor.split(";") if ";" in valor else valor.split(",")
    res = []
    for p in partes:
        limpio = nombre_valido(p.replace("[[", "").replace("]]", "").strip(" '*_`"))
        if limpio.lower() not in _VACIOS and not re.fullmatch(r"HABLANTE_\d+", limpio):
            res.append(limpio)
    return res


def _unicos(nombres: list[str]) -> list[str]:
    vistos, res = set(), []
    for n in nombres:
        if n and n.lower() not in vistos:
            vistos.add(n.lower())
            res.append(n)
    return res


def extraer_etiquetas(markdown: str) -> tuple[str, list[str], list[str]]:
    """Quita la sección "## Etiquetas" del resumen y devuelve (resto, personas, temas)."""
    m = re.search(r"^## Etiquetas[ \t]*\n(.*?)(?=^## |\Z)", markdown, re.S | re.M)
    if not m:
        return markdown, [], []
    personas, temas = [], []
    for linea in m.group(1).splitlines():
        clave, _, valor = linea.partition(":")
        clave = clave.strip(" -*").lower()
        if clave.startswith("persona"):
            personas += _items(valor)
        elif clave.startswith("tema"):
            temas += _items(valor)
    resto = (markdown[: m.start()] + markdown[m.end():]).rstrip() + "\n"
    return resto, _unicos(personas), _unicos(temas)


def enlazar(markdown: str, nombres: list[str]) -> str:
    """Convierte en [[enlace]] la primera mención de cada nombre (fuera de títulos y bloques de código)."""
    nombres = sorted(_unicos(nombres), key=len, reverse=True)
    if not nombres:
        return markdown
    canon = {n.lower(): n for n in nombres}
    patron = re.compile(r"(?<![\w\[|])(" + "|".join(re.escape(n) for n in nombres) + r")(?![\w\]])", re.I)
    enlazados: set[str] = set()

    def reemplazar(m: re.Match) -> str:
        clave = m.group(1).lower()
        if clave in enlazados:
            return m.group(0)
        enlazados.add(clave)
        destino = canon[clave]
        return f"[[{destino}]]" if m.group(1) == destino else f"[[{destino}|{m.group(1)}]]"

    lineas, en_codigo = [], False
    for linea in markdown.split("\n"):
        if linea.lstrip().startswith("```"):
            en_codigo = not en_codigo
        elif not en_codigo and not linea.startswith("#"):
            linea = patron.sub(reemplazar, linea)
        lineas.append(linea)
    return "\n".join(lineas)


def tareas_de(texto: str) -> list[tuple[bool, str]]:
    """Casillas (hecha, texto) de las secciones "Tareas y pendientes" y "Mis notas" de una nota."""
    res, dentro = [], False
    for linea in texto.splitlines():
        if linea.startswith("## "):
            dentro = linea.strip() in (TAREAS, MIS_NOTAS)
        elif dentro and (m := _TAREA.match(linea)):
            res.append((m.group(1) != " ", m.group(2)))
    return res


def marcar_hechas(texto: str, hechas: set[str]) -> str:
    """Marca [x] en la nota las tareas cuyo texto está en `hechas`."""
    lineas, dentro = [], False
    for linea in texto.split("\n"):
        if linea.startswith("## "):
            dentro = linea.strip() in (TAREAS, MIS_NOTAS)
        elif dentro and (m := _TAREA.match(linea)) and m.group(1) == " " and m.group(2) in hechas:
            linea = linea.replace("[ ]", "[x]", 1)
        lineas.append(linea)
    return "\n".join(lineas)


def marcadas_en_indice(texto: str) -> list[tuple[str, str]]:
    """(nota, tarea) marcadas como hechas en Pendientes o en una nota diaria."""
    res, nota = [], None
    for linea in texto.splitlines():
        if linea.startswith("#"):
            m = re.search(r"\[\[([^\]|#]+)", linea) if linea.startswith("### ") else None
            nota = m.group(1) if m else None
        elif (m := _TAREA.match(linea)) and m.group(1) != " ":
            if d := _DESDE.search(m.group(2)):
                res.append((d.group(1), m.group(2)[: d.start()]))
            elif nota:
                res.append((nota, m.group(2)))
    return res


def mis_notas_de(ruta: Path) -> str:
    """Lo que el usuario escribió en un archivo que se va a regenerar."""
    if not ruta.exists():
        return ""
    previo = ruta.read_text(encoding="utf-8")
    if f"\n{MIS_NOTAS}\n" in previo:
        return previo.split(f"\n{MIS_NOTAS}\n", 1)[1].strip()
    if previo.rstrip().endswith(MIS_NOTAS) or GENERADO in previo:
        return ""
    return _FRONTMATTER.sub("", previo).strip()  # nota hecha a mano: se conserva completa


def bloque_pendientes(notas: list[dict]) -> str:
    """Sección de tareas abiertas por grabación (con el formato que entiende la sincronización)."""
    abiertas = [
        f"### [[{n['nombre']}|{_DIAS[n['fecha'].weekday()][:3]} {n['fecha']:%d %H:%M} · {n['titulo']}]]\n"
        + "\n".join(f"- [ ] {x}" for ok, x in n["tareas"] if not ok)
        for n in notas if any(not ok for ok, _ in n["tareas"])
    ]
    return "## Pendientes abiertos\n\n" + ("\n\n".join(abiertas) if abiertas else "Ninguno.")


def dia_largo(d: date) -> str:
    return f"{_DIAS[d.weekday()].capitalize()} {d.day} de {_MESES[d.month - 1]} de {d.year}"


def _escribir_si_cambia(ruta: Path, contenido: str) -> None:
    if not ruta.exists() or ruta.read_text(encoding="utf-8") != contenido:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text(contenido, encoding="utf-8")


def _fecha(carpeta: Path) -> datetime:
    try:
        return datetime.strptime(carpeta.name[:15], "%Y-%m-%d_%H%M")
    except ValueError:
        return datetime.fromtimestamp(carpeta.stat().st_mtime)


def _yaml_lista(clave: str, valores: list[str]) -> list[str]:
    if not valores:
        return [f"{clave}: []"]
    return [f"{clave}:"] + [f'  - "{v}"' for v in valores]


class Boveda:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.raiz = Path(cfg["boveda"]).expanduser()
        self.notas = self.raiz / cfg["carpeta_notas"]
        self.personas = self.raiz / cfg["carpeta_personas"]
        self.temas = self.raiz / cfg["carpeta_temas"]
        self.diario = self.raiz / cfg.get("carpeta_diario", "Diario")
        self.pendientes = self.raiz / f'{cfg.get("nota_pendientes", "Pendientes")}.md'
        self.semanas = self.raiz / cfg.get("carpeta_semanas", "Semanas")
        self.trabajo = self.raiz / cfg.get("carpeta_trabajo", "Trabajo")

    @staticmethod
    def _existentes(carpeta: Path) -> list[str]:
        return sorted(p.stem for p in carpeta.glob("*.md")) if carpeta.is_dir() else []

    def pista(self, personas_conocidas: list[str] = ()) -> str:
        """Texto para el modelo: nombres que ya existen, para que los reutilice tal cual."""
        temas = self._existentes(self.temas)[:200]
        personas = _unicos(self._existentes(self.personas) + list(personas_conocidas))[:200]
        partes = []
        if temas:
            partes.append("Temas que ya existen en el segundo cerebro (si alguno aplica, usa el nombre exacto): "
                          + "; ".join(temas))
        if personas:
            partes.append("Personas que ya existen (si es la misma persona, usa el nombre exacto): "
                          + "; ".join(personas))
        return "\n".join(partes)

    @staticmethod
    def _ficha(nombre: str, tipo: str) -> str:
        return (f"---\ntipo: {tipo}\n---\n# {nombre}\n\n"
                "Las grabaciones relacionadas aparecen en el panel **Enlaces entrantes** (backlinks).\n")

    def _crear_ficha(self, carpeta: Path, nombre: str, tipo: str) -> None:
        ruta = carpeta / f"{nombre}.md"
        if ruta.exists():
            return  # nunca se sobrescribe: es del usuario
        carpeta.mkdir(parents=True, exist_ok=True)
        ruta.write_text(self._ficha(nombre, tipo), encoding="utf-8")

    def quitar_ficha_sin_tocar(self, carpeta: Path, nombre: str, tipo: str) -> bool:
        """Borra la ficha solo si sigue tal como la creó la app (si el usuario escribió algo, se queda)."""
        ruta = carpeta / f"{nombre}.md"
        if not ruta.exists():
            return False
        texto = ruta.read_text(encoding="utf-8")
        # La vacía que creó la app, o una escrita por la app donde el usuario no agregó notas
        if texto == self._ficha(nombre, tipo) or (GENERADO in texto and not mis_notas_de(ruta)):
            ruta.unlink()
            return True
        return False

    def escribir(self, carpeta: Path, markdown: str, t: Transcripcion | None, origen: str = "") -> Path:
        """Crea o actualiza la nota de la grabación de `carpeta` (carpeta de salida). Devuelve su ruta."""
        carpeta = Path(carpeta)
        clase = clase_de(markdown)
        if not clase and t is not None and t.segmentos and t.duracion <= MAX_PERSONAL:
            voces = {s.hablante for s in t.segmentos if s.hablante}
            if len(voces) == 1:  # una sola voz (con la separación de voces activa)
                clase = PERSONAL
        cuerpo, personas, temas = extraer_etiquetas(markdown)
        if t is not None:
            personas = _unicos(personas + [n for n in (t.hablantes or {}).values() if n])
        personas = [nombre_valido(p) for p in personas if nombre_valido(p)]
        temas = [nombre_valido(x) for x in temas if nombre_valido(x)]

        fecha = _fecha(carpeta)
        titulo = next((l[2:].strip() for l in cuerpo.splitlines() if l.startswith("# ")), carpeta.name)
        nombre = nombre_valido(f"{fecha:%Y-%m-%d %H%M} {titulo}")

        # Dónde quedó la nota la vez anterior (el título puede cambiar al regenerar el resumen)
        registro = carpeta / "obsidian.json"
        anterior = None
        if registro.exists():
            previo_reg = json.loads(registro.read_text(encoding="utf-8"))
            anterior = self.raiz / previo_reg["nota"]
            origen = origen or previo_reg.get("origen", "")
        ruta = self.notas / f"{nombre}.md"
        n = 2
        while ruta.exists() and ruta != anterior:
            ruta = self.notas / f"{nombre} ({n}).md"
            n += 1

        mis_notas, hechas = "", set()
        if anterior and anterior.exists():
            previo = anterior.read_text(encoding="utf-8")
            hechas = {x for ok, x in tareas_de(previo) if ok}
            if f"\n{MIS_NOTAS}\n" in previo:
                mis_notas = previo.split(f"\n{MIS_NOTAS}\n", 1)[1].strip()

        props = ["---", "tipo: grabación", f"fecha: {fecha:%Y-%m-%dT%H:%M}"]
        if t is not None:
            props.append(f'duracion: "{_mmss(t.duracion)}"')
        props += _yaml_lista("personas", [f"[[{p}]]" for p in personas])
        props += _yaml_lista("temas", [f"[[{x}]]" for x in temas])
        if clase:
            props.append(f'clase: "{clase}"')
        if origen:
            props.append(f'origen: "{origen}"')
        props += [f'archivos: "{carpeta.as_posix()}"', "tags:", "  - grabacion"]
        if clase == PERSONAL:
            props.append("  - nota-de-voz")
        props.append("---")

        partes = ["\n".join(props), enlazar(cuerpo.strip(), personas + temas)]
        if t is not None and t.segmentos and self.cfg.get("incluir_transcripcion", True):
            cita = "\n".join(f"> {l}" if l else ">" for l in salida.a_texto(t).strip().splitlines())
            partes.append(f"## Transcripción\n\n> [!quote]- Transcripción completa\n{cita}")
        partes.append(f"{MIS_NOTAS}\n\n{mis_notas}".rstrip())

        self.notas.mkdir(parents=True, exist_ok=True)
        ruta.write_text(marcar_hechas("\n\n".join(partes) + "\n", hechas), encoding="utf-8")
        if anterior and anterior.exists() and anterior != ruta:
            anterior.unlink()
        registro.write_text(
            json.dumps({"nota": ruta.relative_to(self.raiz).as_posix(), "origen": origen}, ensure_ascii=False), encoding="utf-8"
        )

        for p in personas:
            self._crear_ficha(self.personas, p, "persona")
        for x in temas:
            self._crear_ficha(self.temas, x, "tema")
        self.actualizar_indices()
        return ruta

    # --- Pendientes y notas diarias ---
    def _leer_notas(self) -> list[dict]:
        notas = []
        for ruta in [r for c in (self.notas, self.trabajo) if c.is_dir() for r in c.glob("*.md")]:
            if ".sync-conflict-" in ruta.name:  # copias en conflicto de Syncthing: no son grabaciones
                continue
            texto = ruta.read_text(encoding="utf-8")
            m = re.search(r"^fecha: (\d{4}-\d{2}-\d{2}T\d{2}:\d{2})", texto, re.M)
            try:
                fecha = datetime.fromisoformat(m.group(1)) if m else datetime.strptime(ruta.stem[:15], "%Y-%m-%d %H%M")
            except ValueError:
                fecha = datetime.fromtimestamp(ruta.stat().st_mtime)
            titulo = next((l[2:].strip() for l in _FRONTMATTER.sub("", texto).splitlines() if l.startswith("# ")),
                          ruta.stem)
            dur = re.search(r'^duracion: "?([^"\n]+)', texto, re.M)
            clase = re.search(r'^clase: "?([^"\n]+)', texto, re.M)
            notas.append({"ruta": ruta, "nombre": ruta.stem, "texto": texto, "fecha": fecha,
                          "titulo": titulo, "duracion": dur.group(1) if dur else "",
                          "clase": clase.group(1).strip() if clase else "",
                          "tareas": tareas_de(texto)})
        return sorted(notas, key=lambda n: (n["fecha"], n["nombre"]), reverse=True)

    def _copias_en_conflicto(self) -> list[Path]:
        """Copias que deja Syncthing cuando el PC y el celular cambian a la vez un índice
        ("Pendientes.sync-conflict-20261215-180315-LMYQPPF.md")."""
        copias = sorted(self.raiz.glob(f"{self.pendientes.stem}.sync-conflict-*.md"))
        for c in (self.diario, self.semanas, self.personas, self.temas):
            if c.is_dir():
                copias += sorted(c.glob("*.sync-conflict-*.md"))
        return copias

    def _sincronizar_hechas(self, notas: list[dict]) -> None:
        """Lo marcado [x] en Pendientes o en el diario se marca también en la nota de la grabación.
        También lo marcado en las copias en conflicto de Syncthing, que luego salen de la bóveda."""
        hechas: dict[str, set[str]] = defaultdict(set)
        copias = self._copias_en_conflicto()
        indices = [self.pendientes] + [r for c in (self.diario, self.semanas, self.personas, self.temas)
                                     if c.is_dir() for r in sorted(c.glob("*.md")) if r not in copias]
        for indice in indices + copias:
            if indice.exists():
                for nota, tarea in marcadas_en_indice(indice.read_text(encoding="utf-8")):
                    hechas[nota].add(tarea)
        for n in notas:
            if hechas.get(n["nombre"]):
                nuevo = marcar_hechas(n["texto"], hechas[n["nombre"]])
                if nuevo != n["texto"]:
                    n["ruta"].write_text(nuevo, encoding="utf-8")
                    n["texto"], n["tareas"] = nuevo, tareas_de(nuevo)
        for copia in copias:
            self._retirar_copia(copia)

    def _retirar_copia(self, copia: Path) -> None:
        """Saca de la bóveda una copia en conflicto ya aprovechada (queda en .conflictos/, oculta en
        Obsidian). Si en "Mis notas" tiene algo que el original no tiene, se deja para revisarla a mano."""
        original = copia.with_name(re.sub(r"\.sync-conflict-[^.]+$", "", copia.stem) + ".md")
        mias = mis_notas_de(copia)
        if mias and (not original.exists() or mias not in original.read_text(encoding="utf-8")):
            return
        destino = self.raiz / ".conflictos" / copia.relative_to(self.raiz)
        try:
            destino.parent.mkdir(parents=True, exist_ok=True)
            copia.replace(destino)
        except OSError:
            pass  # abierta en otro programa: se intenta en la próxima vuelta

    def actualizar_indices(self, hoy: date | None = None) -> None:
        """Regenera la nota de Pendientes y las notas diarias a partir de las grabaciones."""
        with _cerrojo_indices:
            notas = self._leer_notas()
            self._sincronizar_hechas(notas)
            self._escribir_pendientes(notas, hoy or date.today())
            self._escribir_diario(notas)
            self._actualizar_semanas(notas)
            self._actualizar_fichas(notas)

    def _actualizar_fichas(self, notas: list[dict]) -> None:
        """En las fichas de personas y temas escritas por la app, los pendientes se mantienen al día."""
        from .fichas import TIPOS, bloque_pendientes, notas_de

        for tipo, carpeta in (("persona", self.personas), ("tema", self.temas)):
            if not carpeta.is_dir():
                continue
            patron = re.compile(rf"^{re.escape(TIPOS[tipo]['pendientes'])}.*?(?=^## )", re.S | re.M)
            for ruta in carpeta.glob("*.md"):
                texto = ruta.read_text(encoding="utf-8")
                if GENERADO not in texto:
                    continue
                nombre = ruta.stem
                bloque = bloque_pendientes(nombre, notas_de(nombre, notas, tipo), tipo)
                _escribir_si_cambia(ruta, patron.sub(lambda _: bloque + "\n\n", texto, count=1))

    def _actualizar_semanas(self, notas: list[dict]) -> None:
        """En los resúmenes semanales, solo la lista de pendientes se mantiene al día (sin volver a resumir)."""
        if not self.semanas.is_dir():
            return
        for ruta in self.semanas.glob("*.md"):
            texto = ruta.read_text(encoding="utf-8")
            desde = re.search(r"^desde: (\S+)", texto, re.M)
            hasta = re.search(r"^hasta: (\S+)", texto, re.M)
            if not (desde and hasta):
                continue
            d, h = date.fromisoformat(desde.group(1)), date.fromisoformat(hasta.group(1))
            de_la_semana = sorted((n for n in notas if d <= n["fecha"].date() <= h), key=lambda n: n["fecha"])
            nuevo = re.sub(r"^## Pendientes abiertos\n.*?(?=^## )", lambda _: bloque_pendientes(de_la_semana) + "\n\n",
                           texto, count=1, flags=re.S | re.M)
            _escribir_si_cambia(ruta, nuevo)

    def _escribir_pendientes(self, notas: list[dict], hoy: date) -> None:
        partes = ["---\ntipo: pendientes\n" + GENERADO + "\n---\n# Pendientes",
                  "Se actualiza solo. Marca una tarea como hecha aquí, en la nota diaria o en la grabación: "
                  "en menos de un minuto queda hecha en todas partes y sale de esta lista. "
                  "Para ponerle fecha a una, escribe al final 📅 y la fecha, p. ej. 📅 2026-12-15."]
        grupos = {"⏰ Vencidas": [], "📌 Hoy": [], "🗓️ Esta semana": [], "📆 Más adelante": []}
        sin_fecha = []
        for n in notas:
            tareas = []
            for ok, x in n["tareas"]:
                if ok:
                    continue
                d = fecha_tarea(x)
                if d is None:
                    tareas.append(x)
                    continue
                grupo = ("⏰ Vencidas" if d < hoy else "📌 Hoy" if d == hoy
                         else "🗓️ Esta semana" if d <= hoy + timedelta(days=7) else "📆 Más adelante")
                grupos[grupo].append((d, f"- [ ] {x} · desde [[{n['nombre']}|{n['fecha'].day} "
                                         f"{_MESES[n['fecha'].month - 1][:3]}]]"))
            if tareas:
                sin_fecha.append(f"### [[{n['nombre']}|{n['fecha']:%Y-%m-%d %H:%M} · {n['titulo']}]]\n"
                                 + "\n".join(f"- [ ] {x}" for x in tareas))
        con_fecha = [f"**{g}**\n" + "\n".join(l for _, l in sorted(lineas, key=lambda x: x[0]))
                     for g, lineas in grupos.items() if lineas]
        if con_fecha:
            partes.append("## Con fecha\n\n" + "\n\n".join(con_fecha))
        if sin_fecha:
            partes.append("## Sin fecha\n\n" + "\n\n".join(sin_fecha))
        if not con_fecha and not sin_fecha:
            partes.append("No hay pendientes abiertos.")
        partes.append(f"{MIS_NOTAS}\n\n{mis_notas_de(self.pendientes)}".rstrip())
        _escribir_si_cambia(self.pendientes, "\n\n".join(partes) + "\n")

    def _escribir_diario(self, notas: list[dict]) -> None:
        por_dia: dict[date, list[dict]] = defaultdict(list)
        for n in notas:
            por_dia[n["fecha"].date()].append(n)
        if self.diario.is_dir():  # días que ya tenían nota diaria, aunque se haya borrado la grabación
            for ruta in self.diario.glob("*.md"):
                try:
                    por_dia.setdefault(date.fromisoformat(ruta.stem), [])
                except ValueError:
                    pass
        dias = sorted(por_dia)
        for i, dia in enumerate(dias):
            ruta = self.diario / f"{dia.isoformat()}.md"
            navegacion = " · ".join(x for x in (
                f"[[{dias[i - 1].isoformat()}|← {dias[i - 1].isoformat()}]]" if i > 0 else "",
                f"[[{dias[i + 1].isoformat()}|{dias[i + 1].isoformat()} →]]" if i + 1 < len(dias) else "",
            ) if x)
            partes = [f"---\ntipo: diario\nfecha: {dia.isoformat()}\n{GENERADO}\ntags:\n  - diario\n---\n"
                      f"# {dia_largo(dia)}"]
            if navegacion:
                partes.append(navegacion)
            del_dia = sorted(por_dia[dia], key=lambda n: n["fecha"])
            personales = [n for n in del_dia if n["clase"] == PERSONAL]
            if personales:  # notas de voz propias: se leen aquí mismo, como un diario
                voz = ["## Notas de voz"]
                for n in personales:
                    bloque = f"### [[{n['nombre']}|{n['fecha']:%H:%M} · {n['titulo']}]]"
                    resumen = seccion(_FRONTMATTER.sub("", n["texto"]), "Resumen")
                    if resumen:
                        bloque += "\n" + resumen
                    if n["tareas"]:
                        bloque += "\n\n" + "\n".join(f"- [{'x' if ok else ' '}] {x}" for ok, x in n["tareas"])
                    voz.append(bloque)
                partes.append("\n\n".join(voz))
            grabaciones = ["## Grabaciones"]
            for n in (n for n in del_dia if n["clase"] not in (PERSONAL, TRABAJO)):
                bloque = f"### [[{n['nombre']}|{n['fecha']:%H:%M} · {n['titulo']}]]"
                if n["duracion"]:
                    bloque += f" ({n['duracion']})"
                if n["tareas"]:
                    bloque += "\n" + "\n".join(f"- [{'x' if ok else ' '}] {x}" for ok, x in n["tareas"])
                grabaciones.append(bloque)
            if len(grabaciones) > 1 or not personales:
                if len(grabaciones) == 1:
                    grabaciones.append("Sin grabaciones.")
                partes.append("\n\n".join(grabaciones))
            trabajo = [n for n in del_dia if n["clase"] == TRABAJO and n["nombre"] != ESTADO_TRABAJO]
            if trabajo:
                partes.append("\n\n".join(["## Trabajo"] + [
                    f"### [[{n['nombre']}|{n['titulo']}]]\n{seccion(n['texto'], 'Resumen')}".rstrip()
                    for n in trabajo]))
            partes.append(f"{MIS_NOTAS}\n\n{mis_notas_de(ruta)}".rstrip())
            _escribir_si_cambia(ruta, "\n\n".join(partes) + "\n")
