"""Pruebas del segundo cerebro en Obsidian (sin red: el "modelo" es un cliente falso)."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor import __main__ as cli  # noqa: E402
from transcriptor import config as mod_config  # noqa: E402
from transcriptor import obsidian  # noqa: E402
from transcriptor.proceso import Procesador  # noqa: E402
from transcriptor.transcribir import Segmento, Transcripcion  # noqa: E402

RESUMEN = """# Clase de contratos laborales

## Resumen
Ana explicó el contrato a término fijo. Juan preguntó por la prima y ana respondió.

## Puntos clave
- Contrato a término fijo [00:05]

## Tareas y pendientes
- [ ] Leer el Código Sustantivo del Trabajo (Juan, viernes)

## Mapa conceptual
```mermaid
mindmap
  root((Contratos))
    Ana
```

## Etiquetas
Personas: Ana; [[Juan]]; HABLANTE_2
Temas: Derecho laboral; Contratos
"""


class _Respuesta:
    def __init__(self, texto):
        self.stop_reason = "end_turn"
        self.content = [type("B", (), {"type": "text", "text": texto})()]


class ClienteFalso:
    """Imita client.beta.messages.stream(...) y guarda lo que se le pidió."""

    def __init__(self, texto=RESUMEN):
        self.texto, self.pedidos = texto, []
        cliente = self

        class _Stream:
            def __init__(self, **kw):
                cliente.pedidos.append(kw)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def get_final_message(self):
                return _Respuesta(cliente.texto)

        self.beta = type("Beta", (), {"messages": type("M", (), {"stream": staticmethod(lambda **kw: _Stream(**kw))})})


class MotorFalso:
    def transcribir(self, ruta, al_avanzar=None):
        return Transcripcion([Segmento(0.0, 4.0, "Hoy vemos el contrato a término fijo."),
                              Segmento(5.0, 8.0, "¿Y la prima?")], "es", 8.0)


class PruebasObsidian(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["grabadora"]["activo"] = False
        self.cfg["obsidian"].update(activo=True, boveda=str(self.tmp / "boveda"))
        self.boveda = self.tmp / "boveda"
        self.cfg["carpeta_entrada"].mkdir()
        self.audio = self.cfg["carpeta_entrada"] / "clase.mp3"
        self.audio.write_bytes(b"audio")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def procesar(self, cliente=None):
        cliente = cliente or ClienteFalso()
        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=cliente)
        return p, p.procesar(self.audio), cliente

    def nota(self):
        notas = list((self.boveda / "Grabaciones").glob("*.md"))
        self.assertEqual(len(notas), 1, notas)
        return notas[0], notas[0].read_text(encoding="utf-8")

    def test_extraer_etiquetas(self):
        resto, personas, temas = obsidian.extraer_etiquetas(RESUMEN)
        self.assertEqual(personas, ["Ana", "Juan"])  # sin corchetes ni HABLANTE_N
        self.assertEqual(temas, ["Derecho laboral", "Contratos"])
        self.assertNotIn("## Etiquetas", resto)
        self.assertIn("## Mapa conceptual", resto)
        self.assertEqual(obsidian.extraer_etiquetas("# Sin etiquetas\n"), ("# Sin etiquetas\n", [], []))

    def test_enlazar_primera_mencion(self):
        texto = obsidian.enlazar("# Ana\nana y Ana María hablaron. Ana otra vez.\n```\nAna\n```", ["Ana", "Ana María"])
        self.assertEqual(
            texto, "# Ana\n[[Ana|ana]] y [[Ana María]] hablaron. Ana otra vez.\n```\nAna\n```"
        )

    def test_nombres_validos(self):
        self.assertEqual(obsidian.nombre_valido('  Reunión: "Q4" [borrador] #1 / ok? '), "Reunión Q4 borrador 1 ok")

    def test_nota_completa(self):
        _, destino, cliente = self.procesar()
        ruta, texto = self.nota()
        self.assertEqual(ruta.name, ruta.name[:16] + "Clase de contratos laborales.md")
        self.assertTrue(texto.startswith("---\ntipo: grabación\nfecha: "))
        self.assertIn('  - "[[Ana]]"\n  - "[[Juan]]"', texto)
        self.assertIn('  - "[[Derecho laboral]]"\n  - "[[Contratos]]"', texto)
        self.assertIn('duracion: "00:08"', texto)
        self.assertIn("[[Ana]] explicó el contrato", texto)
        self.assertIn("[[Juan]] preguntó", texto)
        self.assertIn("ana respondió", texto)  # solo la primera mención
        self.assertIn("    Ana\n```", texto)  # el mapa conceptual queda intacto
        self.assertNotIn("## Etiquetas", texto)
        self.assertIn("> [!quote]- Transcripción completa\n> Hoy vemos el contrato", texto)
        self.assertTrue(texto.rstrip().endswith("## Mis notas"))
        # Fichas de personas y temas
        for ficha in ["Personas/Ana.md", "Personas/Juan.md", "Temas/Derecho laboral.md", "Temas/Contratos.md"]:
            self.assertTrue((self.boveda / ficha).exists(), ficha)
        # resumen.md conserva las etiquetas
        self.assertIn("## Etiquetas", (destino / "resumen.md").read_text(encoding="utf-8"))
        # El modelo pidió el resumen sin saber de temas previos (bóveda vacía)
        self.assertNotIn("ya existen", cliente.pedidos[0]["messages"][0]["content"])

    def test_reutiliza_temas_y_personas_existentes(self):
        (self.boveda / "Temas").mkdir(parents=True)
        (self.boveda / "Temas" / "Derecho laboral.md").write_text("mi ficha", encoding="utf-8")
        (self.boveda / "Personas").mkdir()
        (self.boveda / "Personas" / "Moisés Rey.md").write_text("yo", encoding="utf-8")
        _, _, cliente = self.procesar()
        pedido = cliente.pedidos[0]["messages"][0]["content"]
        self.assertIn("Temas que ya existen en el segundo cerebro (si alguno aplica, usa el nombre exacto): "
                      "Derecho laboral", pedido)
        self.assertIn("Personas que ya existen (si es la misma persona, usa el nombre exacto): Moisés Rey", pedido)
        self.assertIn("## Etiquetas", cliente.pedidos[0]["system"])
        # Las fichas del usuario no se sobrescriben
        self.assertEqual((self.boveda / "Temas" / "Derecho laboral.md").read_text(encoding="utf-8"), "mi ficha")

    def test_regenerar_conserva_mis_notas_y_renombra(self):
        p, destino, _ = self.procesar()
        ruta, texto = self.nota()
        ruta.write_text(texto + "Idea: comparar con el contrato indefinido.\n", encoding="utf-8")

        nuevo = RESUMEN.replace("# Clase de contratos laborales", "# Contratos a término fijo")
        p.cliente_claude = ClienteFalso(nuevo)
        p._resumir(p.motor.transcribir(None), destino, destino.name)
        ruta2, texto2 = self.nota()  # sigue habiendo una sola nota
        self.assertTrue(ruta2.name.endswith("Contratos a término fijo.md"))
        self.assertFalse(ruta.exists())
        self.assertTrue(texto2.rstrip().endswith("## Mis notas\n\nIdea: comparar con el contrato indefinido."))

    def test_hablantes_reconocidos_son_personas(self):
        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=ClienteFalso("# Nota\n\n## Resumen\nHola."))
        destino = p.procesar(self.audio)
        t = Transcripcion([Segmento(0, 1, "hola", "HABLANTE_1")], "es", 1.0, {"HABLANTE_1": "Moisés Rey"})
        p.a_obsidian(destino, t=t)
        _, texto = self.nota()
        self.assertIn('personas:\n  - "[[Moisés Rey]]"', texto)
        self.assertIn("temas: []", texto)

    def test_desactivado_no_escribe(self):
        self.cfg["obsidian"]["activo"] = False
        self.procesar()
        self.assertFalse(self.boveda.exists())

    def test_comando_obsidian_pasa_lo_ya_procesado(self):
        self.cfg["obsidian"]["activo"] = False
        self.procesar()  # procesado antes de activar Obsidian
        config = self.tmp / "config.yaml"
        config.write_text(
            f"carpeta_entrada: '{self.cfg['carpeta_entrada'].as_posix()}'\n"
            f"carpeta_salida: '{self.cfg['carpeta_salida'].as_posix()}'\n"
            f"grabadora: {{activo: false}}\n"
            f"obsidian: {{activo: true, boveda: '{self.boveda.as_posix()}'}}\n",
            encoding="utf-8",
        )
        self.assertEqual(cli.main(["--config", str(config), "obsidian"]), 0)
        _, texto = self.nota()
        self.assertIn("[[Ana]] explicó", texto)

    def test_reescribir_conserva_origen(self):
        p, destino, _ = self.procesar()
        self.assertIn('origen: "clase.mp3"', self.nota()[1])
        p.a_obsidian(destino)  # p. ej. desde el comando "obsidian", que no sabe el nombre del audio
        self.assertIn('origen: "clase.mp3"', self.nota()[1])

    def test_pendientes_y_diario(self):
        p, destino, _ = self.procesar()
        ruta, texto = self.nota()
        tarea = "Leer el Código Sustantivo del Trabajo (Juan, viernes)"
        pend = (self.boveda / "Pendientes.md").read_text(encoding="utf-8")
        self.assertIn(f"### [[{ruta.stem}|", pend)
        self.assertIn(f"- [ ] {tarea}", pend)
        dia = ruta.stem[:10]
        diario = self.boveda / "Diario" / f"{dia}.md"
        d = diario.read_text(encoding="utf-8")
        self.assertIn(f"### [[{ruta.stem}|", d)
        self.assertIn("(00:08)", d)
        self.assertIn(f"- [ ] {tarea}", d)
        self.assertTrue(d.rstrip().endswith("## Mis notas"))

        # El usuario la marca hecha en Pendientes y escribe en el diario
        (self.boveda / "Pendientes.md").write_text(pend.replace("- [ ]", "- [x]"), encoding="utf-8")
        diario.write_text(d.rstrip() + "\n\nLlamar a Ana.\n", encoding="utf-8")
        obsidian.Boveda(self.cfg["obsidian"]).actualizar_indices()
        self.assertIn(f"- [x] {tarea}", ruta.read_text(encoding="utf-8"))  # pasó a la nota de origen
        pend = (self.boveda / "Pendientes.md").read_text(encoding="utf-8")
        self.assertNotIn(tarea, pend)
        self.assertIn("No hay pendientes abiertos.", pend)
        d = diario.read_text(encoding="utf-8")
        self.assertIn(f"- [x] {tarea}", d)
        self.assertTrue(d.rstrip().endswith("## Mis notas\n\nLlamar a Ana."))

        # Reescribir la nota (p. ej. al regenerar el resumen) no reabre la tarea
        p.a_obsidian(destino)
        self.assertIn(f"- [x] {tarea}", self.nota()[1])

    def test_tarea_marcada_en_copia_en_conflicto(self):
        """Syncthing guardó lo del celular como copia: la tarea igual queda hecha y la copia sale."""
        self.procesar()
        ruta, _ = self.nota()
        tarea = "Leer el Código Sustantivo del Trabajo (Juan, viernes)"
        pend = (self.boveda / "Pendientes.md").read_text(encoding="utf-8")
        copia = self.boveda / "Pendientes.sync-conflict-20261215-180315-LMYQPPF.md"
        copia.write_text(pend.replace("- [ ]", "- [x]").replace("\n", "\r\n"), encoding="utf-8")
        con_notas = self.boveda / "Pendientes.sync-conflict-20261215-190000-LMYQPPF.md"
        con_notas.write_text(pend.rstrip() + "\n\nLlamar al banco.\n", encoding="utf-8")
        obsidian.Boveda(self.cfg["obsidian"]).actualizar_indices()
        self.assertIn(f"- [x] {tarea}", ruta.read_text(encoding="utf-8"))
        self.assertFalse(copia.exists())
        self.assertTrue((self.boveda / ".conflictos" / copia.name).exists())
        self.assertTrue(con_notas.exists())  # tiene algo escrito a mano: se deja para revisarla

    def test_diario_respeta_nota_hecha_a_mano(self):
        diario = self.boveda / "Diario"
        diario.mkdir(parents=True)
        self.procesar()
        ruta, _ = self.nota()
        hecha_a_mano = diario / f"{ruta.stem[:10]}.md"
        hecha_a_mano.write_text("---\ntags: [x]\n---\nIdeas sueltas.\n", encoding="utf-8")
        obsidian.Boveda(self.cfg["obsidian"]).actualizar_indices()
        d = hecha_a_mano.read_text(encoding="utf-8")
        self.assertIn("## Grabaciones", d)
        self.assertTrue(d.rstrip().endswith("## Mis notas\n\nIdeas sueltas."))

    def test_dia_largo(self):
        from datetime import date
        self.assertEqual(obsidian.dia_largo(date(2026, 12, 6)), "Domingo 6 de diciembre de 2026")


if __name__ == "__main__":
    unittest.main()
