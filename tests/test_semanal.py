"""Pruebas del resumen semanal en Obsidian, sin internet."""
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_obsidian import ClienteFalso, MotorFalso  # noqa: E402

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import obsidian  # noqa: E402
from transcriptor import semanal as mod  # noqa: E402
from transcriptor.proceso import Procesador  # noqa: E402

CUERPO = """# Semana movida
## En pocas palabras
Se habló de contratos.

### Detalle
- [ ] algo que el modelo no debía poner como casilla

## Decisiones
Ninguna"""


class PruebasSemanal(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["grabadora"]["activo"] = False
        self.cfg["obsidian"].update(activo=True, boveda=str(self.tmp / "boveda"))
        self.cfg["carpeta_entrada"].mkdir()
        self.cliente = ClienteFalso()
        self.p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=self.cliente)
        # Grabadora Sony: lunes 30 nov y jueves 3 dic (semana 49), lunes 7 dic (semana 50)
        for nombre in ["261130_0900.mp3", "261203_1000.mp3", "261207_0800.mp3"]:
            audio = self.cfg["carpeta_entrada"] / nombre
            audio.write_bytes(nombre.encode())
            self.p.procesar(audio)
        self.boveda = self.tmp / "boveda"
        self.cliente.texto = CUERPO
        self.cliente.pedidos.clear()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_semana_cerrada(self):
        s = mod.Semanal(self.p)
        self.assertEqual(s.revisar(ahora=datetime(2026, 12, 6, 19, 59)), [])  # el domingo aún no cierra
        self.assertEqual(s.revisar(ahora=datetime(2026, 12, 6, 20, 0)), ["2026-W49"])
        ruta = self.boveda / "Semanas" / "2026-W49.md"
        texto = ruta.read_text(encoding="utf-8")
        self.assertIn("desde: 2026-11-30\nhasta: 2026-12-06\ngrabaciones: 2\n", texto)
        self.assertIn("# Semana del 30 de noviembre al 6 de diciembre de 2026\n\n## En pocas palabras", texto)
        self.assertNotIn("Semana movida", texto)
        self.assertIn("**Detalle**\n- algo que el modelo", texto)
        self.assertEqual(texto.count("- [ ] Leer el Código"), 2)  # solo las tareas reales
        self.assertIn("### [[2026-11-30 0900 Clase de contratos laborales|lun 30 09:00 · ", texto)
        self.assertIn("- [[2026-12-03|Jueves 3 de diciembre de 2026]]\n    - 10:00 [[2026-12-03 1000 ", texto)
        self.assertTrue(texto.rstrip().endswith("## Mis notas"))
        pedido = self.cliente.pedidos[0]["messages"][0]["content"]
        self.assertIn("Personas: Ana; Juan", pedido)
        self.assertIn("## Tareas y pendientes", pedido)
        self.assertNotIn("Hoy vemos el contrato", pedido)  # sin transcripción
        self.assertNotIn("mermaid", pedido)

        # Sin grabaciones nuevas no se vuelve a resumir
        self.assertEqual(s.revisar(ahora=datetime(2026, 12, 8)), [])
        self.assertEqual(len(self.cliente.pedidos), 1)

        # Marcar una tarea en la semana la marca en la grabación y sale de la lista
        ruta.write_text(texto.replace("- [ ] Leer", "- [x] Leer", 1), encoding="utf-8")
        obsidian.Boveda(self.cfg["obsidian"]).actualizar_indices()
        origen = (self.boveda / "Grabaciones" / "2026-11-30 0900 Clase de contratos laborales.md")
        self.assertIn("- [x] Leer", origen.read_text(encoding="utf-8"))
        texto = ruta.read_text(encoding="utf-8")
        self.assertEqual(texto.count("- [ ] Leer el Código"), 1)
        self.assertNotIn("lun 30 09:00", texto)

    def test_generar_ya_y_enlaces_entre_semanas(self):
        s = mod.Semanal(self.p)
        s.revisar(ahora=datetime(2026, 12, 6, 21))
        w50 = s.generar(date(2026, 12, 9))
        self.assertEqual(w50.name, "2026-W50.md")
        self.assertIn("[[2026-W49|← 2026-W49]]", w50.read_text(encoding="utf-8"))
        w49 = (self.boveda / "Semanas" / "2026-W49.md").read_text(encoding="utf-8")
        self.assertIn("de 2026\n\n[[2026-W50|2026-W50 →]]\n\n## En pocas palabras", w49)
        self.assertIsNone(s.generar(date(2026, 12, 20)))  # semana sin grabaciones

    def test_titulos(self):
        self.assertEqual(mod.titulo_semana(date(2026, 12, 7)), "Semana del 7 al 13 de diciembre de 2026")
        self.assertEqual(mod.titulo_semana(date(2026, 12, 28)),
                         "Semana del 28 de diciembre de 2026 al 3 de enero de 2027")
        self.assertEqual(mod.id_semana(date(2026, 12, 28)), "2026-W53")


if __name__ == "__main__":
    unittest.main()
