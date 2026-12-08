"""Pruebas de las fichas de personas que se escriben solas, sin internet."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_obsidian import ClienteFalso, MotorFalso  # noqa: E402

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import fichas as mod  # noqa: E402
from transcriptor import obsidian  # noqa: E402
from transcriptor.proceso import Procesador  # noqa: E402

CUERPO = """# Juan
## En pocas palabras
Compañero de clase.

### Detalle
- [ ] casilla que no debía estar

## Lo último
Preguntó por la prima."""


class PruebasFichas(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["grabadora"]["activo"] = False
        self.cfg["obsidian"].update(activo=True, boveda=str(self.tmp / "boveda"))
        self.cfg["carpeta_entrada"].mkdir()
        audio = self.cfg["carpeta_entrada"] / "clase.mp3"
        audio.write_bytes(b"audio")
        self.cliente = ClienteFalso()
        self.p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=self.cliente)
        self.p.procesar(audio)
        self.personas = self.tmp / "boveda" / "Personas"
        self.nota = next((self.tmp / "boveda" / "Grabaciones").glob("*.md"))
        self.cliente.texto = CUERPO
        self.cliente.pedidos.clear()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_fichas_se_escriben_y_se_mantienen(self):
        # Ana tenía algo escrito por el usuario: se conserva en "Mis notas"
        (self.personas / "Ana.md").write_text("---\ntipo: persona\n---\n# Ana\n\nEs mi profesora.\n", encoding="utf-8")
        self.assertEqual(mod.Fichas(self.p).revisar(), ["Ana", "Juan"])
        juan = (self.personas / "Juan.md").read_text(encoding="utf-8")
        self.assertIn("tipo: persona\ngrabaciones: 1\n", juan)
        self.assertIn('temas:\n  - "[[Contratos]]"\n  - "[[Derecho laboral]]"', juan)
        self.assertIn("# Juan\n\n## En pocas palabras\nCompañero de clase.", juan)
        self.assertIn("**Detalle**\n- casilla que no debía estar", juan)
        self.assertIn(f"## Pendientes con Juan\n\n### [[{self.nota.stem}|", juan)
        self.assertIn("- [ ] Leer el Código Sustantivo del Trabajo (Juan, viernes)", juan)
        self.assertIn(f"## Grabaciones\n\n- ", juan)
        self.assertNotIn("Enlaces entrantes", juan)  # la ficha vacía no pasa a "Mis notas"
        self.assertTrue(juan.rstrip().endswith("## Mis notas"))
        ana = (self.personas / "Ana.md").read_text(encoding="utf-8")
        self.assertIn("## Pendientes con Ana\n\nNinguno.", ana)
        self.assertTrue(ana.rstrip().endswith("## Mis notas\n\n# Ana\n\nEs mi profesora."))
        pedido = self.cliente.pedidos[-1]["messages"][0]["content"]
        self.assertTrue(pedido.startswith("Persona: Juan"))
        self.assertNotIn("Hoy vemos el contrato", pedido)  # sin transcripción

        # Sin grabaciones nuevas no se vuelve a llamar al modelo
        self.cliente.pedidos.clear()
        self.assertEqual(mod.Fichas(self.p).revisar(), [])
        self.assertEqual(self.cliente.pedidos, [])

        # Marcar la tarea en la ficha la marca en la grabación y sale de los pendientes de Juan
        (self.personas / "Juan.md").write_text(juan.replace("- [ ] Leer", "- [x] Leer"), encoding="utf-8")
        obsidian.Boveda(self.cfg["obsidian"]).actualizar_indices()
        self.assertIn("- [x] Leer", self.nota.read_text(encoding="utf-8"))
        self.assertIn("## Pendientes con Juan\n\nNinguno.\n\n## ", (self.personas / "Juan.md").read_text(encoding="utf-8"))

        # Al unir a Juan con otro nombre, su ficha escrita por la app (sin notas del usuario) se quita
        self.assertTrue(obsidian.Boveda(self.cfg["obsidian"]).quitar_ficha_sin_tocar(self.personas, "Juan", "persona"))
        self.assertFalse(obsidian.Boveda(self.cfg["obsidian"]).quitar_ficha_sin_tocar(self.personas, "Ana", "persona"))

    def test_menciona(self):
        self.assertTrue(mod.menciona("Llamar a [[Miguel Ángel]] (PAPÁ)", "papá"))
        self.assertTrue(mod.menciona("Preguntar a Raul", "Raúl"))
        self.assertFalse(mod.menciona("Ana María viene", "Mar"))


if __name__ == "__main__":
    unittest.main()
