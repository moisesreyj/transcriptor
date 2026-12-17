"""Pruebas del reconocimiento de voces, sin descargar modelos.

Se simula pyannote con huellas de voz inventadas y se recorre la historia completa:
grabación 1 (nadie conocido) → etiquetar → grabación 2 (reconoce a Juan solo) → corrección.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import HTTPServer
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_flujo import ApiFalsa  # noqa: E402

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import hablantes as hb  # noqa: E402
from transcriptor import obsidian  # noqa: E402
from transcriptor.proceso import Procesador  # noqa: E402
from transcriptor.transcribir import Segmento, Transcripcion  # noqa: E402

rng = np.random.default_rng(7)
VOZ_JUAN = rng.normal(size=256)
VOZ_ANA = rng.normal(size=256)
VOZ_PEDRO = rng.normal(size=256)


def parecida(v, ruido=0.15):
    return v + rng.normal(size=v.shape) * ruido * np.linalg.norm(v) / np.sqrt(v.size)


def palabras(inicio, texto, paso=0.5):
    return [[inicio + i * paso, inicio + (i + 1) * paso, " " + w] for i, w in enumerate(texto.split())]


class MotorConPalabras:
    """Una sola frase de Whisper donde cambia la voz a la mitad (pasa mucho en reuniones)."""

    def transcribir(self, ruta, al_avanzar=None):
        p1 = palabras(0.0, "Buenos días a todos empecemos")  # 0.0 - 2.5 → voz A
        p2 = palabras(2.5, "Gracias Juan yo traigo el informe")  # 2.5 - 5.5 → voz B
        p3 = palabras(6.0, "Perfecto lo revisamos el viernes")  # 6.0 - 8.0 → voz A
        return Transcripcion(
            [
                Segmento(0.0, 5.5, "Buenos días a todos empecemos Gracias Juan yo traigo el informe", palabras=p1 + p2),
                Segmento(6.0, 8.0, "Perfecto lo revisamos el viernes", palabras=p3),
            ],
            "es",
            8.0,
        )


class DiarizadorFalso:
    def __init__(self, voz_a, voz_b):
        self.huellas = {"SPEAKER_00": list(voz_a), "SPEAKER_01": list(voz_b)}

    def diarizar(self, audio):
        turnos = [hb.Turno(0.0, 2.6, "SPEAKER_00"), hb.Turno(2.6, 5.6, "SPEAKER_01"), hb.Turno(5.9, 8.0, "SPEAKER_00")]
        return turnos, self.huellas


def audio_falso(ruta):
    return (np.sin(np.arange(16000 * 8) / 20) * 0.3).astype(np.float32)


class Respuestas:
    def __init__(self, *r):
        self.r, self.preguntas = list(r), []

    def __call__(self, pregunta):
        self.preguntas.append(pregunta)
        return self.r.pop(0)


class PruebasVoces(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servidor = HTTPServer(("127.0.0.1", 0), ApiFalsa)
        threading.Thread(target=cls.servidor.serve_forever, daemon=True).start()
        import anthropic

        os.environ["NO_PROXY"] = "127.0.0.1,localhost"
        cls.cliente = anthropic.Anthropic(api_key="prueba", base_url=f"http://127.0.0.1:{cls.servidor.server_port}")

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["hablantes"]["activo"] = True
        ApiFalsa.peticiones.clear()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _audio(self, nombre):
        ruta = self.tmp / nombre
        ruta.write_bytes(nombre.encode())
        return ruta

    def _procesador(self, voz_a, voz_b):
        return Procesador(
            self.cfg, motor=MotorConPalabras(), cliente_claude=self.cliente,
            diarizador=DiarizadorFalso(voz_a, voz_b), cargar_audio=audio_falso,
        )

    def test_historia_completa(self):
        # --- Grabación 1: la biblioteca está vacía, nadie es conocido
        p = self._procesador(VOZ_JUAN, VOZ_ANA)
        d1 = p.procesar(self._audio("reunion1.mp3"))
        info = hb.leer_info(d1)
        self.assertEqual(hb.pendientes(info), ["HABLANTE_1", "HABLANTE_2"])
        txt = (d1 / "transcripcion.txt").read_text(encoding="utf-8")
        self.assertIn("HABLANTE_1 [00:00]: Buenos días a todos empecemos", txt)
        self.assertIn("HABLANTE_2 [00:02]: Gracias Juan yo traigo el informe", txt)  # frase partida por voz
        self.assertTrue((d1 / "muestras" / "HABLANTE_1.wav").exists())
        pet = ApiFalsa.peticiones[-1]["cuerpo"]["messages"][0]["content"]
        self.assertIn("Posibles nombres", pet)  # le pide a Claude pistas de nombres
        self.assertIn("[00:02] HABLANTE_2: Gracias Juan", pet)

        # --- Etiqueto: HABLANTE_1 = Juan, HABLANTE_2 = Ana
        r = Respuestas("Juan", "Ana")
        salida_pantalla = []
        self.assertTrue(p.etiquetar(d1, preguntar=r, mostrar=salida_pantalla.append))
        self.assertIn("Escuchar:", "\n".join(salida_pantalla))
        self.assertEqual(sorted(p.biblioteca().personas), ["Ana", "Juan"])
        txt = (d1 / "transcripcion.txt").read_text(encoding="utf-8")
        self.assertIn("Juan [00:00]:", txt)
        self.assertIn("Ana [00:02]:", txt)
        ultimo = ApiFalsa.peticiones[-1]["cuerpo"]["messages"][0]["content"]
        self.assertIn("[00:06] Juan: Perfecto", ultimo)  # resumen regenerado con nombres
        self.assertNotIn("Posibles nombres", ultimo)
        self.assertEqual(p.carpetas_pendientes(), [])

        # --- Grabación 2: Juan otra vez (voz parecida) + alguien nuevo
        p2 = self._procesador(parecida(VOZ_JUAN), VOZ_PEDRO)
        d2 = p2.procesar(self._audio("reunion2.mp3"))
        info2 = hb.leer_info(d2)
        self.assertEqual(info2["hablantes"]["HABLANTE_1"]["estado"], "automatico")
        self.assertEqual(info2["hablantes"]["HABLANTE_1"]["nombre"], "Juan")
        self.assertEqual(hb.pendientes(info2), ["HABLANTE_2"])  # solo pregunta por el nuevo
        self.assertIn("Juan [00:00]:", (d2 / "transcripcion.txt").read_text(encoding="utf-8"))
        self.assertEqual(len(p2.biblioteca().personas["Juan"]), 2)  # aprendió de esta grabación

        # Solo pregunta por la voz nueva
        r = Respuestas("Pedro")
        p2.etiquetar(d2, preguntar=r, mostrar=lambda *_: None)
        self.assertEqual(len(r.preguntas), 1)
        self.assertIn("HABLANTE_2", r.preguntas[0])

        # --- Corrección: en la grabación 2 HABLANTE_1 no era Juan sino Carlos
        r = Respuestas("Carlos", "")
        p2.etiquetar(d2, preguntar=r, mostrar=lambda *_: None, todos=True)
        bib = p2.biblioteca()
        self.assertEqual(len(bib.personas["Juan"]), 1)  # se quitó la muestra equivocada
        self.assertEqual([m["origen"] for m in bib.personas["Carlos"]], [f"{d2.name}/HABLANTE_1"])
        self.assertIn("Carlos [00:00]:", (d2 / "transcripcion.txt").read_text(encoding="utf-8"))

    def test_sugerencia_y_omitir(self):
        p = self._procesador(VOZ_JUAN, VOZ_ANA)
        d1 = p.procesar(self._audio("a.mp3"), con_resumen=False)
        p.etiquetar(d1, preguntar=Respuestas("Juan", "-"), mostrar=lambda *_: None, con_resumen=False)
        self.assertEqual(hb.pendientes(hb.leer_info(d1)), [])  # la voz ignorada no se vuelve a preguntar
        self.assertEqual(list(p.biblioteca().personas), ["Juan"])

        # Voz medio parecida a Juan → sugerido (pregunta), Enter acepta la sugerencia
        mezcla = VOZ_JUAN + VOZ_PEDRO * 1.5  # parecido ~55 %
        p2 = self._procesador(mezcla, VOZ_ANA)
        d2 = p2.procesar(self._audio("b.mp3"), con_resumen=False)
        h = hb.leer_info(d2)["hablantes"]["HABLANTE_1"]
        self.assertEqual(h["estado"], "sugerido", h["similitud"])
        self.assertIn("HABLANTE_1 [00:00]", (d2 / "transcripcion.txt").read_text(encoding="utf-8"))
        r = Respuestas("", "")
        p2.etiquetar(d2, preguntar=r, mostrar=lambda *_: None, con_resumen=False)
        self.assertIn("Enter = Juan", r.preguntas[0])
        self.assertIn("Juan [00:00]", (d2 / "transcripcion.txt").read_text(encoding="utf-8"))
        self.assertEqual(hb.pendientes(hb.leer_info(d2)), ["HABLANTE_2"])  # Enter sin sugerencia = después

    def test_una_persona_no_se_asigna_a_dos_voces(self):
        bib = hb.BibliotecaVoces(self.tmp / "v.json")
        bib.agregar("Juan", list(VOZ_JUAN), "x/HABLANTE_1")
        r = bib.identificar({"A": list(parecida(VOZ_JUAN)), "B": list(parecida(VOZ_JUAN, 0.3))}, 0.65, 0.4)
        self.assertEqual(sorted(v["nombre"] for v in r.values() if v["nombre"]), ["Juan"])

    def test_max_muestras(self):
        bib = hb.BibliotecaVoces(self.tmp / "v.json", max_muestras=3)
        for i in range(5):
            bib.agregar("Ana", list(parecida(VOZ_ANA)), f"g{i}/HABLANTE_1")
        self.assertEqual([m["origen"] for m in bib.personas["Ana"]], ["g2/HABLANTE_1", "g3/HABLANTE_1", "g4/HABLANTE_1"])

    def test_cli_voces(self):
        from transcriptor import __main__ as cli

        cfg_yaml = self.tmp / "config.yaml"
        cfg_yaml.write_text(f"carpeta_salida: '{self.tmp / 'salida'}'\n", encoding="utf-8")
        bib = hb.BibliotecaVoces(self.tmp / "salida" / ".voces.json")
        bib.agregar("Juan", [1.0, 0.0], "g/H1")
        bib.guardar()
        self.assertEqual(cli.main(["--config", str(cfg_yaml), "voces", "--borrar", "Juan"]), 0)
        self.assertEqual(hb.BibliotecaVoces(self.tmp / "salida" / ".voces.json").personas, {})

    def test_nombrar_voces_desde_obsidian(self):
        from transcriptor import voces_obsidian as vo

        self.cfg["obsidian"].update(activo=True, boveda=str(self.tmp / "boveda"))
        boveda = self.tmp / "boveda"
        p0 = self._procesador(VOZ_JUAN, VOZ_ANA)
        b = p0.biblioteca()
        b.agregar("Juan Pérez", list(parecida(VOZ_JUAN, 1.5)), "antes/HABLANTE_1")  # parecido, sin confianza
        b.guardar()
        d = p0.procesar(self._audio("reunion1.mp3"))
        nota = boveda / "Voces por nombrar.md"
        texto = nota.read_text(encoding="utf-8")
        nota_grabacion = next((boveda / "Grabaciones").glob("*.md")).stem
        self.assertIn(f"### [[{nota_grabacion}]]", texto)
        self.assertIn("#### HABLANTE_1", texto)
        self.assertIn("#### HABLANTE_2", texto)
        self.assertIn(f"![[Voces/{d.name}/HABLANTE_1.wav]]", texto)
        self.assertTrue((boveda / "Voces" / d.name / "HABLANTE_1.wav").exists())
        self.assertIn("Personas conocidas: Juan Pérez", texto)
        self.assertIn("¿Es **Juan Pérez**?", texto)

        # El usuario escribe en el celular: un nombre conocido sin tildes y uno nuevo
        r = vo.leer_respuestas(texto)
        self.assertEqual(r, {})
        partes = texto.split("#### HABLANTE_2")
        texto = (partes[0].replace("\nNombre:", "\nNombre: juan perez", 1) + "#### HABLANTE_2"
                 + partes[1].replace("\nNombre:", "\nNombre: Ana Gómez", 1))
        nota.write_text(texto, encoding="utf-8")
        self.assertEqual(vo.leer_respuestas(texto),
                         {(nota_grabacion, "HABLANTE_1"): "juan perez", (nota_grabacion, "HABLANTE_2"): "Ana Gómez"})

        p0.nota_de_voces(aplicar=True)
        info = hb.leer_info(d)
        self.assertEqual(hb.nombres_a_mostrar(info), {"HABLANTE_1": "Juan Pérez", "HABLANTE_2": "Ana Gómez"})
        self.assertEqual(sorted(p0.biblioteca().personas), ["Ana Gómez", "Juan Pérez"])
        self.assertIn("No hay voces por nombrar.", nota.read_text(encoding="utf-8"))
        self.assertFalse(any((boveda / "Voces").rglob("*.wav")))  # los audios ya no hacen falta
        self.assertIn("Juan Pérez", (d / "transcripcion.txt").read_text(encoding="utf-8"))

        # Ana estaba repetida con otro nombre: se unen
        ficha = boveda / "Personas" / "Ana Gómez.md"
        ficha.parent.mkdir(exist_ok=True)
        ficha.write_text(obsidian.Boveda._ficha("Ana Gómez", "persona"), encoding="utf-8")
        self.assertEqual(p0.unir_personas("Ana Gómez", "Ana"), [d])
        self.assertEqual(hb.nombres_a_mostrar(hb.leer_info(d))["HABLANTE_2"], "Ana")
        self.assertEqual(sorted(p0.biblioteca().personas), ["Ana", "Juan Pérez"])
        self.assertIn("Ana [00:02]:", (d / "transcripcion.txt").read_text(encoding="utf-8"))
        self.assertFalse(ficha.exists())  # la ficha creada por la app se quita

        # Unir desde el celular: una línea en la nota (sin tildes, con flecha)
        texto = nota.read_text(encoding="utf-8")
        self.assertIn("## Unir personas", texto)
        self.assertEqual(vo.leer_uniones(texto), [])
        texto = texto.replace("\nUnir: \n", "\nUnir: juan perez -> Juan\nUnir: Nadie → Otro\n", 1)
        nota.write_text(texto, encoding="utf-8")
        self.assertEqual(vo.leer_uniones(texto), [("juan perez", "Juan"), ("Nadie", "Otro")])
        p0.nota_de_voces(aplicar=True)
        self.assertEqual(hb.nombres_a_mostrar(hb.leer_info(d))["HABLANTE_1"], "Juan")
        self.assertEqual(sorted(p0.biblioteca().personas), ["Ana", "Juan"])
        texto = nota.read_text(encoding="utf-8")
        self.assertEqual(vo.leer_uniones(texto), [])  # las líneas ya aplicadas desaparecen
        self.assertIn("- ⚠️ No hay nadie llamado «Nadie».\n- ✅ Juan Pérez → Juan (1 grabación(es)).", texto)

        # Mismo nombre con otras mayúsculas: se renombra (y la ficha también, aunque en Windows sea el mismo archivo)
        (boveda / "Personas" / "Juan.md").write_text(obsidian.Boveda._ficha("Juan", "persona"), encoding="utf-8")
        nota.write_text(texto.replace("\nUnir: \n", "\nUnir: juan -> JUAN\nUnir: Juan -> juan\n", 1), encoding="utf-8")
        p0.nota_de_voces(aplicar=True)
        self.assertEqual(hb.nombres_a_mostrar(hb.leer_info(d))["HABLANTE_1"], "juan")
        self.assertEqual(sorted(p0.biblioteca().personas), ["Ana", "juan"])
        self.assertIn("juan.md", [r.name for r in (boveda / "Personas").glob("*.md")])
        self.assertIn("✅ JUAN → juan (1 grabación(es)).", nota.read_text(encoding="utf-8"))

    def test_clasificar_voces_desde_la_app(self):
        from transcriptor import voces_obsidian as vo

        boveda = self.tmp / "boveda"
        self.cfg["obsidian"].update(activo=True, boveda=str(boveda))
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        p = self._procesador(VOZ_JUAN, VOZ_ANA)
        b = p.biblioteca()
        b.agregar("Juan Pérez", list(parecida(VOZ_JUAN, 1.5)), "antes/HABLANTE_1")
        b.guardar()
        d = p.procesar(self._audio("reunion1.mp3"))
        cola_ruta = boveda / ".avisos" / "voces.json"
        cola = json.loads(cola_ruta.read_text(encoding="utf-8"))
        self.assertEqual(cola["personas"], ["Juan Pérez"])
        self.assertEqual([v["id"] for v in cola["voces"]], [f"{d.name}/HABLANTE_1", f"{d.name}/HABLANTE_2"])
        self.assertEqual(cola["voces"][0]["sugerencia"], "Juan Pérez")
        self.assertTrue((boveda / cola["voces"][0]["audio"]).is_file())
        self.assertTrue(cola["voces"][0]["frases"][0]["texto"])

        ruta = self.tmp / "entrada" / "celular" / "voces" / "respuestas.json"
        ruta.parent.mkdir(parents=True)

        def responder(hace=0, **nombres):
            ts = int((time.time() - hace) * 1000)
            previas = json.loads(ruta.read_text(encoding="utf-8"))["respuestas"] if ruta.exists() else {}
            previas.update({f"{d.name}/{v}": {"nombre": n, "ts": ts} for v, n in nombres.items()})
            ruta.write_text(json.dumps({"respuestas": previas}), encoding="utf-8")
            antes = len(ApiFalsa.peticiones)
            p.nota_de_voces(aplicar=True)
            return len(ApiFalsa.peticiones) - antes

        # A medio clasificar no se rehace el resumen; con la última voz se aplican las dos de una vez
        self.assertEqual(responder(HABLANTE_1="juan perez"), 0)
        self.assertEqual(hb.pendientes(hb.leer_info(d)), ["HABLANTE_1", "HABLANTE_2"])
        self.assertEqual(responder(HABLANTE_2="-"), 1)
        info = hb.leer_info(d)["hablantes"]
        self.assertEqual((info["HABLANTE_1"]["nombre"], info["HABLANTE_2"]["estado"]), ("Juan Pérez", "ignorado"))
        self.assertEqual(json.loads(cola_ruta.read_text(encoding="utf-8"))["voces"], [])
        self.assertEqual(responder(), 0)  # lo aplicado no se repite

        # Corregir una voz ya clasificada
        time.sleep(0.01)
        self.assertEqual(responder(HABLANTE_2="Ana"), 1)
        self.assertEqual(hb.leer_info(d)["hablantes"]["HABLANTE_2"]["nombre"], "Ana")

        # Un archivo a medio sincronizar no rompe nada
        ruta.write_text('{"respuestas": {', encoding="utf-8")
        self.assertEqual(vo.VocesObsidian(p).respuestas_celular(), {})

    def test_clasificacion_a_medias_se_aplica_tras_la_espera(self):
        self.cfg["obsidian"].update(activo=True, boveda=str(self.tmp / "boveda"))
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        p = self._procesador(VOZ_JUAN, VOZ_ANA)
        d = p.procesar(self._audio("reunion1.mp3"))
        ruta = self.tmp / "entrada" / "celular" / "voces" / "respuestas.json"
        ruta.parent.mkdir(parents=True)
        ruta.write_text(json.dumps({"respuestas": {
            f"{d.name}/HABLANTE_1": {"nombre": "Juan", "ts": int((time.time() - 600) * 1000)},
            "../fuera/HABLANTE_1": {"nombre": "Nadie", "ts": 1}}}), encoding="utf-8")
        p.nota_de_voces(aplicar=True)
        self.assertEqual(hb.pendientes(hb.leer_info(d)), ["HABLANTE_2"])

    def test_leer_respuestas(self):
        from transcriptor import voces_obsidian as vo

        texto = "\n".join([
            "### [[Nota A]]", "", "#### HABLANTE_1 · 1 intervención", "Nombre: -", "",
            "#### HABLANTE_2 · x", "Nombre:", "", "## Mis notas", "", "#### HABLANTE_3", "Nombre: Nadie",
        ])
        self.assertEqual(vo.leer_respuestas(texto), {("Nota A", "HABLANTE_1"): "-"})


class PruebasPyannoteReal(unittest.TestCase):
    """Usa las clases reales de pyannote.core para validar cómo se lee su salida."""

    def test_lectura_de_salida_pyannote(self):
        try:
            from pyannote.audio.pipelines.speaker_diarization import DiarizeOutput
            from pyannote.core import Annotation, Segment
        except ImportError:
            self.skipTest("pyannote.audio no instalado")

        ann = Annotation()
        ann[Segment(0, 2)] = "SPEAKER_00"
        ann[Segment(2, 4)] = "SPEAKER_01"
        ann[Segment(4, 5)] = "SPEAKER_02"
        emb = np.stack([VOZ_JUAN, VOZ_ANA, np.zeros(256)])  # pyannote pone ceros si no pudo
        recibido = {}

        class PipelineFalso:
            def __call__(self, entrada, **kw):
                recibido.update(entrada=entrada, kw=kw)
                return DiarizeOutput(speaker_diarization=ann, exclusive_speaker_diarization=ann, speaker_embeddings=emb)

        d = hb.Diarizador({"num_speakers": 3, "min_speakers": None})
        d._pipeline = PipelineFalso()
        turnos, huellas = d.diarizar(np.zeros(16000, dtype=np.float32))
        self.assertEqual([(t.inicio, t.etiqueta) for t in turnos], [(0, "SPEAKER_00"), (2, "SPEAKER_01"), (4, "SPEAKER_02")])
        self.assertEqual(sorted(huellas), ["SPEAKER_00", "SPEAKER_01"])  # sin la huella vacía
        self.assertEqual(recibido["kw"], {"num_speakers": 3})
        self.assertEqual(tuple(recibido["entrada"]["waveform"].shape), (1, 16000))
        self.assertEqual(recibido["entrada"]["sample_rate"], 16000)

    def test_cargar_audio_real(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("sin ffmpeg para crear el audio de prueba")
        tmp = Path(tempfile.mkdtemp())
        try:
            mp3 = tmp / "a.mp3"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=2", str(mp3)], check=True)
            audio = hb.cargar_audio(mp3)
            self.assertAlmostEqual(len(audio) / 16000, 2.0, delta=0.1)
            t = Transcripcion([Segmento(0.0, 1.8, "hola", "HABLANTE_1")], "es", 2.0)
            hb.guardar_muestras(audio, t, tmp / "muestras")
            import wave

            with wave.open(str(tmp / "muestras" / "HABLANTE_1.wav")) as w:
                self.assertEqual(w.getframerate(), 16000)
                self.assertGreater(w.getnframes(), 16000)
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main(verbosity=2)
