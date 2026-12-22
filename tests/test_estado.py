"""Pruebas del estado del PC que se muestra en el celular."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor import estado as mod  # noqa: E402


class PruebasEstado(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.raiz = Path(self.tmp.name)
        self.ruta = self.raiz / ".avisos" / "estado.json"

    def tearDown(self):
        self.tmp.cleanup()

    def leer(self):
        return json.loads(self.ruta.read_text(encoding="utf-8"))

    def test_grabacion_de_principio_a_fin(self):
        e = mod.Estado(self.raiz)
        e.empezar("261219_0100.mp3", en_cola=2)
        e.etapa("Transcribiendo")
        d = self.leer()
        self.assertEqual((d["procesando"]["archivo"], d["procesando"]["etapa"], d["en_cola"]),
                         ("261219_0100.mp3", "Transcribiendo", 2))
        nota = self.raiz / "Grabaciones" / "2026-12-19 0100 Audífonos para papá.md"
        e.terminar(en_cola=2, nota=nota, raiz=self.raiz)
        d = self.leer()
        self.assertIsNone(d["procesando"])
        self.assertEqual(d["ultimo"]["titulo"], "2026-12-19 0100 Audífonos para papá")
        self.assertEqual(d["ultimo"]["nota"], "Grabaciones/2026-12-19 0100 Audífonos para papá")
        self.assertTrue(d["pc"])

    def test_error_se_borra_cuando_el_mismo_audio_sale_bien(self):
        e = mod.Estado(self.raiz)
        e.empezar("a.mp3", 0)
        e.terminar(0, error="Sin conexión con Claude")
        self.assertEqual(self.leer()["error"]["archivo"], "a.mp3")
        e.empezar("a.mp3", 0)
        e.terminar(0, nota=self.raiz / "a.md", raiz=self.raiz)
        self.assertIsNone(self.leer()["error"])

    def test_al_reiniciar_queda_lo_ultimo_pero_no_lo_que_estaba_en_curso(self):
        e = mod.Estado(self.raiz)
        e.empezar("a.mp3", 0)
        e.terminar(0, nota=self.raiz / "a.md", raiz=self.raiz)
        e.empezar("b.mp3", 0)  # se apagó a medias
        e2 = mod.Estado(self.raiz)
        e2.latido()
        d = self.leer()
        self.assertIsNone(d["procesando"])
        self.assertEqual(d["ultimo"]["titulo"], "a")

    def test_la_primera_vez_toma_la_ultima_grabacion_de_la_boveda(self):
        (self.raiz / "Grabaciones").mkdir()
        (self.raiz / "Grabaciones" / "2026-12-19 0102 Prototipo.md").write_text("x", encoding="utf-8")
        mod.Estado(self.raiz)
        self.assertEqual(self.leer()["ultimo"]["nota"], "Grabaciones/2026-12-19 0102 Prototipo")

    def test_sin_boveda_no_hace_nada(self):
        e = mod.Estado(None)
        e.empezar("a.mp3", 0)
        e.terminar(0)
        self.assertFalse(self.ruta.exists())


if __name__ == "__main__":
    unittest.main()
