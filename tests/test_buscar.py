"""Pruebas de la nota "Buscar": momentos exactos de las grabaciones donde se dijo algo."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_obsidian import ClienteFalso, MotorFalso  # noqa: E402

from transcriptor import buscar as mod  # noqa: E402
from transcriptor import config as mod_config  # noqa: E402
from transcriptor.proceso import Procesador  # noqa: E402


class PruebasBuscar(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["grabadora"]["activo"] = False
        self.cfg["obsidian"].update(activo=True, boveda=str(self.tmp / "boveda"), espera_pregunta=0)
        self.cfg["carpeta_entrada"].mkdir()
        self.p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=ClienteFalso())
        for nombre in ["261203_1000.mp3", "261206_2102.mp3"]:
            audio = self.cfg["carpeta_entrada"] / nombre
            audio.write_bytes(nombre.encode())
            self.p.procesar(audio)
        self.nota = self.tmp / "boveda" / "Buscar.md"

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_terminos_y_resaltado(self):
        self.assertEqual(mod.terminos('Término "a TÉRMINO fijo" prima'), ["a termino fijo", "termino", "prima"])
        self.assertEqual(mod._resaltar("el contrato a término fijo", ["termino"]), "el contrato a **término** fijo")
        largo = "palabra " * 60 + "clave" + " otra" * 60
        self.assertIn("**clave**", mod._resaltar(mod._recortar(largo, ["clave"]), ["clave"]))
        self.assertLess(len(mod._recortar(largo, ["clave"])), mod.CONTEXTO + 3)

    def test_buscar_sin_tildes_todas_las_palabras(self):
        lineas, total = mod.Buscar(self.p).buscar("TERMINO contrato")
        self.assertEqual(total, 2)
        self.assertTrue(lineas[0].startswith("- [[2026-12-06 2102 "))  # la más reciente primero
        self.assertIn("|6 dic 2026 21:02]] · **00:00**: Hoy vemos el **contrato** a **término** fijo.", lineas[0])
        self.assertEqual(mod.Buscar(self.p).buscar("contrato prima"), ([], 0))  # en segmentos distintos

    def test_nota_desde_el_celular(self):
        b = mod.Buscar(self.p)
        self.assertEqual(b.revisar(), 0)  # crea la nota
        texto = self.nota.read_text(encoding="utf-8")
        self.assertIn("Buscar:\n\n## Resultados", texto)
        self.nota.write_text(texto.replace("Buscar:\n", "Buscar: prima\n", 1), encoding="utf-8")
        self.assertEqual(b.revisar(), 1)
        texto = self.nota.read_text(encoding="utf-8")
        self.assertIn("Buscar:\n\n## Resultados\n\n### 🔎 prima · 2 momentos\n*", texto)
        self.assertIn("· **00:05**: ¿Y la **prima**?", texto)
        self.assertEqual(b.revisar(), 0)  # ya no hay búsquedas pendientes
        for i in range(mod.MAX_BUSQUEDAS + 1):
            texto = self.nota.read_text(encoding="utf-8")
            self.nota.write_text(texto.replace("Buscar:\n", f"Buscar: nada{i}\n", 1), encoding="utf-8")
            b.revisar()
        texto = self.nota.read_text(encoding="utf-8")
        self.assertEqual(texto.count("### 🔎"), mod.MAX_BUSQUEDAS)  # solo las últimas
        self.assertIn(f"### 🔎 nada{mod.MAX_BUSQUEDAS} · 0 momentos", texto)
        self.assertIn("No se dijo en ninguna grabación.", texto)
        self.assertNotIn("🔎 prima", texto)


if __name__ == "__main__":
    unittest.main()
