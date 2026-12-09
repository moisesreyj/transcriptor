"""Pruebas de pendientes con fecha, notas de voz en el diario y fichas de temas (sin red)."""
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_obsidian import RESUMEN, ClienteFalso, MotorFalso  # noqa: E402

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import fichas as mod_fichas  # noqa: E402
from transcriptor import obsidian  # noqa: E402
from transcriptor.avisos import Avisos  # noqa: E402
from transcriptor.proceso import Procesador  # noqa: E402
from transcriptor.transcribir import Segmento, Transcripcion  # noqa: E402

HOY = date(2026, 12, 8)

FICHA_TEMA = """## En pocas palabras
El remate de la casa sigue en trámite.

## Cómo ha ido
- **6 dic**: se habló del remate.

## Decisiones
Ninguna

## Preguntas abiertas
Ninguna"""


def escribir_nota(carpeta: Path, nombre: str, fecha: str, tareas: list[str], temas=(), clase="",
                  resumen="Se habló de varias cosas."):
    props = ["---", "tipo: grabación", f"fecha: {fecha}"]
    props += obsidian._yaml_lista("temas", [f"[[{x}]]" for x in temas])
    if clase:
        props.append(f'clase: "{clase}"')
    props.append("---")
    cuerpo = (f"# {nombre[16:]}\n\n## Resumen\n{resumen}\n\n## Tareas y pendientes\n"
              + "\n".join(tareas) + "\n\n## Mis notas\n")
    carpeta.mkdir(parents=True, exist_ok=True)
    ruta = carpeta / f"{nombre}.md"
    ruta.write_text("\n".join(props) + "\n" + cuerpo, encoding="utf-8")
    return ruta


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["grabadora"]["activo"] = False
        self.cfg["obsidian"].update(activo=True, boveda=str(self.tmp / "boveda"))
        self.raiz = self.tmp / "boveda"
        self.notas = self.raiz / "Grabaciones"
        self.bov = obsidian.Boveda(self.cfg["obsidian"])

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def leer(self, relativa: str) -> str:
        return (self.raiz / relativa).read_text(encoding="utf-8")


class PruebasFormatos(unittest.TestCase):
    def test_fecha_de_tarea(self):
        self.assertEqual(obsidian.fecha_tarea("Llamar a Raúl (MAMÁ) 📅 2026-12-15"), date(2026, 12, 15))
        self.assertEqual(obsidian.fecha_tarea("Llamar 📅2026-01-02"), date(2026, 1, 2))
        self.assertIsNone(obsidian.fecha_tarea("Llamar a Raúl (fin de año)"))
        self.assertIsNone(obsidian.fecha_tarea("Algo 📅 2026-13-40"))

    def test_clase(self):
        self.assertEqual(obsidian.clase_de("## Etiquetas\nPersonas: Yo\nTipo: Nota personal.\n"), obsidian.PERSONAL)
        self.assertEqual(obsidian.clase_de("## Etiquetas\nTipo: reunión\n"), "reunión")
        self.assertEqual(obsidian.clase_de(RESUMEN), "")


class PruebasPendientes(Base):
    def test_se_agrupan_por_fecha_y_se_marcan_desde_pendientes(self):
        a = escribir_nota(self.notas, "2026-12-06 2254 Conversación familiar", "2026-12-06T22:54", [
            "- [ ] Preguntar a Raúl por el remate (MAMÁ) 📅 2026-12-07",
            "- [ ] Comprar penicilina (PAPÁ) 📅 2026-12-08",
            "- [ ] Ordenar la casa",
        ])
        escribir_nota(self.notas, "2026-12-07 0230 Pendientes del lunes", "2026-12-07T02:30", [
            "- [ ] Comprar las piezas del Mazda 📅 2026-12-12",
            "- [ ] Renovar el SOAT 📅 2027-03-01",
            "- [x] Ya hecha 📅 2026-12-01",
        ])
        # Una copia en conflicto de Syncthing no es otra grabación
        (self.notas / "2026-12-06 2254 Conversación familiar.sync-conflict-20261207-175139-X.md").write_text(
            a.read_text(encoding="utf-8"), encoding="utf-8")
        self.bov.actualizar_indices(HOY)
        texto = self.leer("Pendientes.md")
        self.assertIn("## Con fecha\n\n**⏰ Vencidas**\n- [ ] Preguntar a Raúl por el remate (MAMÁ) 📅 2026-12-07 "
                      "· desde [[2026-12-06 2254 Conversación familiar|6 dic]]", texto)
        self.assertIn("**📌 Hoy**\n- [ ] Comprar penicilina (PAPÁ) 📅 2026-12-08 · desde", texto)
        self.assertIn("**🗓️ Esta semana**\n- [ ] Comprar las piezas del Mazda 📅 2026-12-12 · desde "
                      "[[2026-12-07 0230 Pendientes del lunes|7 dic]]", texto)
        self.assertIn("**📆 Más adelante**\n- [ ] Renovar el SOAT", texto)
        self.assertIn("## Sin fecha\n\n### [[2026-12-06 2254 Conversación familiar|", texto)
        self.assertEqual(texto.count("Ordenar la casa"), 1)
        self.assertNotIn("Ya hecha", texto)

        # Marcarla en Pendientes la marca en la grabación y la saca de la lista
        (self.raiz / "Pendientes.md").write_text(texto.replace("- [ ] Preguntar a Raúl", "- [x] Preguntar a Raúl"),
                                                 encoding="utf-8")
        self.bov.actualizar_indices(HOY)
        self.assertIn("- [x] Preguntar a Raúl por el remate (MAMÁ) 📅 2026-12-07", a.read_text(encoding="utf-8"))
        self.assertNotIn("Preguntar a Raúl", self.leer("Pendientes.md"))
        self.assertNotIn("⏰ Vencidas", self.leer("Pendientes.md"))

    def test_aviso_una_vez_al_dia(self):
        escribir_nota(self.notas, "2026-12-07 0230 Pendientes del lunes", "2026-12-07T02:30", [
            "- [ ] Comprar penicilina 📅 2026-12-08",
            "- [ ] Llamar a Raúl 📅 2026-12-01",
            "- [ ] Algo sin fecha",
        ])
        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=ClienteFalso())
        self.assertFalse(p.recordar_pendientes(datetime(2026, 12, 8, 6, 0)))   # antes de las 7
        self.assertTrue(p.recordar_pendientes(datetime(2026, 12, 8, 7, 5)))
        self.assertFalse(p.recordar_pendientes(datetime(2026, 12, 8, 15, 0)))  # ya avisó hoy
        avisos = Avisos(self.raiz).leer()
        self.assertEqual(len(avisos), 1)
        self.assertEqual(avisos[0]["titulo"], "📌 Pendientes: 1 para hoy, 1 vencida(s)")
        self.assertEqual(avisos[0]["texto"], "Comprar penicilina · Llamar a Raúl")
        self.assertEqual(avisos[0]["nota"], "Pendientes")
        # Sin nada vencido ni para hoy no avisa, pero tampoco vuelve a revisar ese día
        self.assertFalse(p.recordar_pendientes(datetime(2026, 11, 1, 8, 0)))
        self.assertEqual(json.loads((self.tmp / "salida" / ".recordatorio.json").read_text())["ultimo"], "2026-11-01")


class PruebasNotasDeVoz(Base):
    def test_la_nota_personal_va_al_diario(self):
        md = RESUMEN.replace("Temas: Derecho laboral; Contratos", "Temas: Organización personal\nTipo: nota personal")
        carpeta = self.tmp / "salida" / "2026-12-07_0230_nota"
        carpeta.mkdir(parents=True)
        ruta = self.bov.escribir(carpeta, md, None)
        texto = ruta.read_text(encoding="utf-8")
        self.assertIn('clase: "nota personal"', texto)
        self.assertIn("  - grabacion\n  - nota-de-voz\n---", texto)
        diario = self.leer("Diario/2026-12-07.md")
        self.assertIn(f"## Notas de voz\n\n### [[{ruta.stem}|02:30 · Clase de contratos laborales]]\n"
                      "[[Ana]] explicó el contrato a término fijo.", diario)
        self.assertIn("- [ ] Leer el Código Sustantivo del Trabajo", diario)
        self.assertNotIn("## Grabaciones", diario)

        # Otra grabación del mismo día (conversación) sí va a "Grabaciones"
        otra = self.tmp / "salida" / "2026-12-07_1000_reunion"
        otra.mkdir()
        self.bov.escribir(otra, RESUMEN.replace("# Clase de", "# Reunión de"), None)
        diario = self.leer("Diario/2026-12-07.md")
        self.assertLess(diario.index("## Notas de voz"), diario.index("## Grabaciones"))
        self.assertIn("## Grabaciones\n\n### [[2026-12-07 1000 Reunión de contratos laborales|10:00", diario)

    def test_una_sola_voz_es_nota_personal(self):
        carpeta = self.tmp / "salida" / "2026-12-07_0230_nota"
        carpeta.mkdir(parents=True)
        una = Transcripcion([Segmento(0.0, 4.0, "Mañana compro la penicilina.", "HABLANTE_1")], "es", 60.0,
                            {"HABLANTE_1": "Moisés Rey"})
        self.assertIn('clase: "nota personal"', self.bov.escribir(carpeta, RESUMEN, una).read_text(encoding="utf-8"))
        # Sin separación de voces no se adivina
        sin_voces = Transcripcion([Segmento(0.0, 4.0, "Hola.")], "es", 60.0)
        self.assertNotIn("clase:", self.bov.escribir(carpeta, RESUMEN, sin_voces).read_text(encoding="utf-8"))

    def test_el_resumen_conoce_la_fecha(self):
        self.cfg["carpeta_entrada"].mkdir()
        audio = self.cfg["carpeta_entrada"] / "nota.mp3"
        audio.write_bytes(b"audio")
        cliente = ClienteFalso()
        Procesador(self.cfg, motor=MotorFalso(), cliente_claude=cliente).procesar(audio)
        pedido = cliente.pedidos[0]
        self.assertIn("Fecha de la grabación: ", pedido["messages"][0]["content"])
        self.assertIn("📅 2026-12-15", pedido["system"])
        self.assertIn("Tipo: \"nota personal\"", pedido["system"])


class PruebasFichasTemas(Base):
    def test_ficha_de_tema_con_dos_grabaciones(self):
        escribir_nota(self.notas, "2026-12-06 2254 Conversación familiar", "2026-12-06T22:54",
                      ["- [ ] Preguntar a Raúl por el remate"], temas=["Herencia y propiedad", "Vida familiar"])
        b = escribir_nota(self.notas, "2026-12-07 0019 Dinero y finca", "2026-12-07T00:19",
                          ["- [ ] Llamar al notario"], temas=["Herencia y propiedad"])
        temas = self.raiz / "Temas"
        temas.mkdir()
        for t in ("Herencia y propiedad", "Vida familiar"):
            (temas / f"{t}.md").write_text(obsidian.Boveda._ficha(t, "tema"), encoding="utf-8")
        cliente = ClienteFalso(FICHA_TEMA)
        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=cliente)
        f = mod_fichas.Fichas(p, "tema")
        self.assertEqual(f.revisar(), ["Herencia y propiedad"])  # "Vida familiar" sale en una sola
        self.assertEqual(f.revisar(), [])                        # ya al día
        self.assertIn("Tema: Herencia y propiedad", cliente.pedidos[0]["messages"][0]["content"])
        self.assertIn("## Cómo ha ido", cliente.pedidos[0]["system"])
        texto = self.leer("Temas/Herencia y propiedad.md")
        self.assertIn("tipo: tema\ngrabaciones: 2\n", texto)
        self.assertIn("## Cómo ha ido\n- **6 dic**: se habló del remate.", texto)
        self.assertIn("## Pendientes del tema\n\n### [[2026-12-07 0019 Dinero y finca|", texto)
        self.assertIn("- [ ] Preguntar a Raúl por el remate", texto)
        self.assertEqual(self.leer("Temas/Vida familiar.md"), obsidian.Boveda._ficha("Vida familiar", "tema"))

        # Marcar una tarea en la ficha del tema la marca en la grabación y la quita del bloque
        (temas / "Herencia y propiedad.md").write_text(
            texto.replace("- [ ] Llamar al notario", "- [x] Llamar al notario"), encoding="utf-8")
        self.bov.actualizar_indices(HOY)
        self.assertIn("- [x] Llamar al notario", b.read_text(encoding="utf-8"))
        self.assertNotIn("Llamar al notario", self.leer("Temas/Herencia y propiedad.md"))


if __name__ == "__main__":
    unittest.main()
