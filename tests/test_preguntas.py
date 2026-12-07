"""Pruebas de la nota "Preguntas" (preguntarle al segundo cerebro), sin internet."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_obsidian import ClienteFalso, MotorFalso  # noqa: E402

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import preguntas as mod  # noqa: E402
from transcriptor.proceso import Procesador  # noqa: E402


class PruebasPreguntas(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["grabadora"]["activo"] = False
        self.cfg["obsidian"].update(activo=True, boveda=str(self.tmp / "boveda"), espera_pregunta=0)
        self.cfg["carpeta_entrada"].mkdir()
        audio = self.cfg["carpeta_entrada"] / "clase.mp3"
        audio.write_bytes(b"audio")
        self.cliente = ClienteFalso()
        self.p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=self.cliente)
        self.p.procesar(audio)
        self.nota_grabacion = next((self.tmp / "boveda" / "Grabaciones").glob("*.md")).stem
        self.nota = self.tmp / "boveda" / "Preguntas.md"

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def preguntar(self, texto, respuesta):
        contenido = self.nota.read_text(encoding="utf-8")
        self.nota.write_text(contenido.replace("Pregunta:\n", f"Pregunta: {texto}\n", 1), encoding="utf-8")
        self.cliente.texto = respuesta
        self.cliente.pedidos.clear()
        return mod.Preguntas(self.p).revisar()

    def test_preguntar_desde_la_nota(self):
        self.assertEqual(mod.Preguntas(self.p).revisar(), 0)  # la primera vez solo crea la nota
        self.assertIn("Pregunta:\n\n## Respuestas", self.nota.read_text(encoding="utf-8"))

        n = self.preguntar("¿Qué hay que leer?", f"# Lectura\nEl Código Sustantivo [[{self.nota_grabacion}]] [00:05]")
        self.assertEqual(n, 1)
        texto = self.nota.read_text(encoding="utf-8")
        self.assertIn("Pregunta:\n\n## Respuestas\n\n### ¿Qué hay que leer?\n*", texto)
        self.assertIn(f"**Lectura**\nEl Código Sustantivo [[{self.nota_grabacion}]]", texto)  # sin títulos
        pedido = self.cliente.pedidos[0]["messages"][0]["content"]
        self.assertIn(f'<nota nombre="{self.nota_grabacion}">', pedido)
        self.assertIn("Hoy vemos el contrato", pedido)  # incluye la transcripción
        self.assertTrue(pedido.endswith("Pregunta: ¿Qué hay que leer?"))

        # Una segunda pregunta queda arriba; la anterior se conserva
        self.preguntar("¿Y la prima?", "No lo dice.")
        texto = self.nota.read_text(encoding="utf-8")
        self.assertLess(texto.index("### ¿Y la prima?"), texto.index("### ¿Qué hay que leer?"))
        self.assertEqual(mod.Preguntas(self.p).revisar(), 0)  # nada nuevo: no vuelve a preguntar

    def test_espera_a_que_termine_de_escribir(self):
        mod.Preguntas(self.p).revisar()
        self.cfg["obsidian"]["espera_pregunta"] = 3600
        self.assertEqual(self.preguntar("¿Qué hay que leer?", "x"), 0)
        self.assertIn("Pregunta: ¿Qué hay que leer?", self.nota.read_text(encoding="utf-8"))

    def test_elige_notas_cuando_hay_muchas(self):
        pr = mod.Preguntas(self.p)
        self.cliente.texto = f'Estas: ["{self.nota_grabacion}", "No existe"]'
        muchas = pr._notas() * (mod.MAX_ELEGIDAS + 1)
        elegidas = pr._elegir("¿algo?", muchas)
        self.assertEqual([n["nombre"] for n in elegidas], [self.nota_grabacion])
        catalogo = self.cliente.pedidos[-1]["messages"][0]["content"]
        self.assertIn(f"- [[{self.nota_grabacion}]] | ", catalogo)
        self.assertIn("personas: Ana, Juan | temas: Derecho laboral, Contratos | [[Ana]] explicó", catalogo)

    def test_preguntas_de(self):
        texto = "# Preguntas\nPregunta: uno\n**Pregunta:** dos\nPregunta:\n## Respuestas\nPregunta: vieja\n"
        self.assertEqual(mod.preguntas_de(texto), ["uno", "dos"])


if __name__ == "__main__":
    unittest.main()
