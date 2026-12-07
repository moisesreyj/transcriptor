"""Pruebas sin red ni modelo: motor falso + servidor local que imita la API de Claude."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import salida  # noqa: E402
from transcriptor.proceso import Procesador  # noqa: E402
from transcriptor.transcribir import Segmento, Transcripcion  # noqa: E402

RESUMEN_MD = """# Reunión de presupuesto

## Resumen
Se revisó el presupuesto del trimestre.

## Puntos clave
- Gastos en marketing [00:05]

## Decisiones
- Reducir viajes

## Tareas y pendientes
- [ ] Enviar informe (Ana, viernes)

## Preguntas abiertas
Ninguna

## Mapa conceptual
```mermaid
mindmap
  root((Presupuesto))
    Marketing
      Redes sociales
    Viajes
```"""


class MotorFalso:
    llamadas = 0

    def transcribir(self, ruta, al_avanzar=None):
        MotorFalso.llamadas += 1
        if al_avanzar:
            al_avanzar(1.0)
        return Transcripcion(
            [Segmento(0.0, 4.2, "Hola, revisemos el presupuesto."), Segmento(5.0, 9.8, "Hay que reducir viajes.")],
            "es",
            9.8,
        )


def _sse(evento, datos):
    return f"event: {evento}\ndata: {json.dumps(datos)}\n\n".encode()


class ApiFalsa(BaseHTTPRequestHandler):
    peticiones: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        cuerpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ApiFalsa.peticiones.append({"ruta": self.path, "headers": dict(self.headers), "cuerpo": cuerpo})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        msg = {"id": "msg_1", "type": "message", "role": "assistant", "model": cuerpo["model"], "content": [],
               "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}
        self.wfile.write(_sse("message_start", {"type": "message_start", "message": msg}))
        self.wfile.write(_sse("content_block_start", {"type": "content_block_start", "index": 0,
                                                      "content_block": {"type": "text", "text": ""}}))
        self.wfile.write(_sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                                      "delta": {"type": "text_delta", "text": RESUMEN_MD}}))
        self.wfile.write(_sse("content_block_stop", {"type": "content_block_stop", "index": 0}))
        self.wfile.write(_sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                                                "usage": {"output_tokens": 50}}))
        self.wfile.write(_sse("message_stop", {"type": "message_stop"}))


class PruebasFlujo(unittest.TestCase):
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
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["grabadora"]["activo"] = False  # que no tome una grabadora real conectada
        self.cfg["carpeta_entrada"].mkdir()
        self.audio = self.cfg["carpeta_entrada"] / "reunion.mp3"
        self.audio.write_bytes(b"audio falso")
        MotorFalso.llamadas = 0
        ApiFalsa.peticiones.clear()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_flujo_completo(self):
        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=self.cliente)
        destino = p.procesar(self.audio)

        for nombre in ["transcripcion.txt", "transcripcion.srt", "transcripcion.json", "resumen.md", "mapa.html"]:
            self.assertTrue((destino / nombre).exists(), nombre)
        self.assertIn("00:00:05,000 --> 00:00:09,800", (destino / "transcripcion.srt").read_text(encoding="utf-8"))
        self.assertIn("mindmap", (destino / "mapa.html").read_text(encoding="utf-8"))
        self.assertTrue(p.ya_procesado(self.audio))

        # La petición que realmente arma el SDK
        pet = ApiFalsa.peticiones[0]
        c = pet["cuerpo"]
        self.assertEqual(c["model"], "claude-opus-5-5")
        self.assertEqual(c["fallbacks"], "default")
        self.assertEqual(c["output_config"], {"effort": "medium"})
        self.assertTrue(c["stream"])
        self.assertIn("server-side-fallback-2026-07-01", pet["headers"].get("anthropic-beta", ""))
        self.assertIn("[00:05] Hay que reducir viajes.", c["messages"][0]["content"])

    def test_reutiliza_transcripcion_si_falla_resumen(self):
        class ClienteRoto:
            class beta:
                class messages:
                    @staticmethod
                    def stream(**kw):
                        raise RuntimeError("sin internet")

        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=ClienteRoto())
        with self.assertRaises(RuntimeError):
            p.procesar(self.audio)
        self.assertFalse(p.ya_procesado(self.audio))  # se reintentará luego

        p2 = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=self.cliente)
        p2.procesar(self.audio)
        self.assertEqual(MotorFalso.llamadas, 1)  # no volvió a transcribir

    def test_sin_resumen(self):
        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=self.cliente)
        destino = p.procesar(self.audio, con_resumen=False)
        self.assertFalse((destino / "resumen.md").exists())
        self.assertEqual(ApiFalsa.peticiones, [])

    def test_vigilante_procesa_archivo_nuevo(self):
        from transcriptor import vigilante

        self.cfg["espera_archivo_estable"] = 1
        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=self.cliente)
        # Papelera de la app del celular, sincronizada por Syncthing: no se procesa
        papelera = self.cfg["carpeta_entrada"] / "celular" / ".trash"
        papelera.mkdir(parents=True)
        (papelera / "borrada.m4a").write_bytes(b"x" * 100)
        detener = threading.Event()
        resultado = []
        hilo = threading.Thread(target=lambda: resultado.append(vigilante.vigilar(p, self.cfg, detener)), daemon=True)
        hilo.start()
        time.sleep(1)
        nuevo = self.cfg["carpeta_entrada"] / "clase.m4a"
        nuevo.write_bytes(b"x" * 100)
        (self.cfg["carpeta_entrada"] / "notas.txt").write_text("no es audio")
        (papelera / "otra.m4a").write_bytes(b"x" * 100)

        try:
            limite = time.time() + 15
            while time.time() < limite and not (p.ya_procesado(nuevo) and p.ya_procesado(self.audio)):
                time.sleep(0.5)
            self.assertTrue(p.ya_procesado(self.audio))  # el que ya estaba
            self.assertTrue(p.ya_procesado(nuevo))  # el que llegó después
            time.sleep(1.5)  # margen por si la papelera se procesara (no debe)
            self.assertEqual(MotorFalso.llamadas, 2)

            # Un segundo "vigilar" (p. ej. a mano, con la tarea de Windows corriendo) no arranca
            with self.assertLogs("transcriptor", "ERROR"):
                self.assertFalse(vigilante.vigilar(p, self.cfg))
        finally:
            detener.set()
            hilo.join(5)
        self.assertEqual(resultado, [True])
        # Al detenerse suelta el candado: se puede volver a vigilar
        candado = vigilante.bloquear_instancia(self.cfg["carpeta_salida"] / ".vigilar.lock")
        self.assertIsNotNone(candado)
        candado.close()

    def test_carpeta_con_nombre_del_celular(self):
        # Grabadora de Samsung: espacio no separable y punto final antes de la extensión
        audio = self.cfg["carpeta_entrada"] / "lunes, 1 h 09 min a. m..m4a"
        audio.write_bytes(b"x")
        destino = Procesador(self.cfg).carpeta_para(audio)
        self.assertTrue(destino.name.endswith("_lunes, 1 h 09 min a. m"), destino.name)
        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=self.cliente)
        self.assertEqual(p.procesar(audio).name, destino.name)
        self.assertTrue((destino / "resumen.md").exists())

    def test_revision_periodica_sin_avisos_del_observador(self):
        """Si el observador no avisa (como pasó en segundo plano con Syncthing), la revisión lo encuentra."""
        from unittest import mock

        from transcriptor import vigilante

        class ObservadorSordo:
            def schedule(self, *a, **k):
                pass

            def start(self):
                pass

            def is_alive(self):
                return True

            def stop(self):
                pass

            def join(self, *a):
                pass

        self.cfg.update(espera_archivo_estable=0, revision_periodica=1)
        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=self.cliente)
        detener = threading.Event()
        with mock.patch.object(vigilante, "Observer", ObservadorSordo):
            hilo = threading.Thread(target=vigilante.vigilar, args=(p, self.cfg, detener), daemon=True)
            hilo.start()
            try:
                time.sleep(0.5)
                nuevo = self.cfg["carpeta_entrada"] / "llego_sin_aviso.mp3"
                nuevo.write_bytes(b"x" * 10)
                limite = time.time() + 10
                while time.time() < limite and not p.ya_procesado(nuevo):
                    time.sleep(0.2)
                self.assertTrue(p.ya_procesado(nuevo))
            finally:
                detener.set()
                hilo.join(5)

    def test_nombre_sony_da_la_fecha_y_evita_duplicados(self):
        import os

        p = Procesador(self.cfg, motor=MotorFalso(), cliente_claude=self.cliente)
        # Copiada por la app de Android: el archivo tiene la fecha de hoy, el nombre la de la grabación
        por_celular = self.cfg["carpeta_entrada"] / "celular" / "261206_1151.mp3"
        por_celular.parent.mkdir()
        por_celular.write_bytes(b"grabacion sony")
        self.assertEqual(p.carpeta_para(por_celular).name, "2026-12-06_1151_261206_1151")
        p.procesar(por_celular)
        # La misma grabación llega después por el USB del PC, con otra fecha de archivo: no se repite
        por_usb = self.cfg["carpeta_entrada"] / "grabadora" / "261206_1151.mp3"
        por_usb.parent.mkdir()
        por_usb.write_bytes(b"grabacion sony")
        os.utime(por_usb, (1_700_000_000, 1_700_000_000))
        self.assertTrue(p.ya_procesado(por_usb))
        # Copia duplicada por Android con otro nombre: tampoco se repite
        duplicada = self.cfg["carpeta_entrada"] / "celular" / "261206_1151 (1).mp3"
        duplicada.write_bytes(b"grabacion sony")
        self.assertTrue(p.ya_procesado(duplicada))
        # Otro tamaño = otra grabación
        por_usb.write_bytes(b"otra")
        self.assertFalse(p.ya_procesado(por_usb))
        # Nombres que no son de Sony siguen usando la fecha del archivo
        from transcriptor.proceso import fecha_grabacion

        from datetime import date

        self.assertEqual(fecha_grabacion(self.audio).date(), date.today())
        invalida = self.cfg["carpeta_entrada"] / "261399_9999.mp3"  # parece Sony, pero no es una fecha
        invalida.write_bytes(b"x")
        self.assertEqual(fecha_grabacion(invalida).date(), date.today())

    def test_es_audio_ignora_ocultos(self):
        from transcriptor.vigilante import es_audio

        base = Path("C:/entrada")
        self.assertTrue(es_audio(base / "celular" / "nota.M4A", base))
        self.assertFalse(es_audio(base / "celular" / ".trash" / "nota.m4a", base))
        self.assertFalse(es_audio(base / ".stversions" / "nota.m4a", base))
        self.assertFalse(es_audio(base / ".nota.m4a.parcial", base))
        self.assertFalse(es_audio(base / "notas.txt", base))
        self.assertTrue(es_audio(Path("C:/.oculta/entrada/nota.mp3"), Path("C:/.oculta/entrada")))

    def test_extraer_mermaid(self):
        self.assertTrue(salida.extraer_mermaid(RESUMEN_MD).startswith("mindmap"))
        self.assertIsNone(salida.extraer_mermaid("sin diagrama"))


class OllamaFalso(BaseHTTPRequestHandler):
    peticiones: list = []
    codigo = 200

    def log_message(self, *a):
        pass

    def do_POST(self):
        cuerpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        OllamaFalso.peticiones.append({"ruta": self.path, "cuerpo": cuerpo})
        if OllamaFalso.codigo != 200:
            self.send_response(OllamaFalso.codigo)
            self.end_headers()
            self.wfile.write(b'{"error":"model not found"}')
            return
        es_notas = "parte" in cuerpo["messages"][0]["content"].lower() and "### Parte" not in cuerpo["messages"][1]["content"]
        contenido = "- nota de la parte" if es_notas and "Archivo:" not in cuerpo["messages"][1]["content"] else (
            "<think>razonando...</think>\n" + RESUMEN_MD.replace("Marketing", "Marketing (digital) [2026]")
        )
        resp = {"model": cuerpo["model"], "message": {"role": "assistant", "content": contenido}, "done": True}
        datos = json.dumps(resp).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)


class PruebasOllama(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servidor = HTTPServer(("127.0.0.1", 0), OllamaFalso)
        threading.Thread(target=cls.servidor.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["resumen"]["motor"] = "ollama"
        self.cfg["resumen"]["ollama"]["url"] = f"http://127.0.0.1:{self.servidor.server_port}"
        self.audio = self.tmp / "confidencial.mp3"
        self.audio.write_bytes(b"audio")
        OllamaFalso.peticiones.clear()
        OllamaFalso.codigo = 200

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_resumen_local_corto(self):
        destino = Procesador(self.cfg, motor=MotorFalso()).procesar(self.audio)
        md = (destino / "resumen.md").read_text(encoding="utf-8")
        self.assertNotIn("<think>", md)
        self.assertIn("    Marketing digital 2026", md)  # nodo del mapa saneado
        self.assertIn("root((Presupuesto))", md)  # la raíz se respeta
        self.assertEqual(len(OllamaFalso.peticiones), 1)
        c = OllamaFalso.peticiones[0]["cuerpo"]
        self.assertEqual(OllamaFalso.peticiones[0]["ruta"], "/api/chat")
        self.assertEqual(c["model"], "qwen3:8b")
        self.assertEqual(c["options"]["num_ctx"], 16384)
        self.assertIs(c["think"], False)
        self.assertFalse(c["stream"])

    def test_resumen_local_por_partes(self):
        class MotorLargo:
            def transcribir(self, ruta, al_avanzar=None):
                segs = [Segmento(i * 10.0, i * 10.0 + 9, f"frase número {i} " + "palabra " * 40) for i in range(300)]
                return Transcripcion(segs, "es", 3000.0)

        self.cfg["resumen"]["ollama"]["contexto_tokens"] = 8192
        Procesador(self.cfg, motor=MotorLargo()).procesar(self.audio)
        n = len(OllamaFalso.peticiones)
        self.assertGreater(n, 2)  # varias partes + resumen final
        final = OllamaFalso.peticiones[-1]["cuerpo"]["messages"][1]["content"]
        self.assertIn("<notas>", final)
        self.assertIn("### Parte 1", final)
        self.assertIn("[49:50]", OllamaFalso.peticiones[-2]["cuerpo"]["messages"][1]["content"])  # última parte

    def test_modelo_no_descargado(self):
        from transcriptor.resumir_local import ErrorOllama

        OllamaFalso.codigo = 404
        with self.assertRaisesRegex(ErrorOllama, "ollama pull qwen3:8b"):
            Procesador(self.cfg, motor=MotorFalso()).procesar(self.audio)

    def test_ollama_apagado(self):
        from transcriptor.resumir_local import ErrorOllama

        self.cfg["resumen"]["ollama"]["url"] = "http://127.0.0.1:9"
        with self.assertRaisesRegex(ErrorOllama, "No pude conectar"):
            Procesador(self.cfg, motor=MotorFalso()).procesar(self.audio)

    def test_bandera_resumen_local(self):
        from transcriptor import __main__ as cli

        llamado = {}
        original = Procesador.procesar
        try:
            Procesador.procesar = lambda self, ruta, con_resumen=None: llamado.setdefault("motor", self.config["resumen"]["motor"])
            cli.main(["--config", "no_existe.yaml", "--resumen-local", "procesar", str(self.audio)])
        finally:
            Procesador.procesar = original
        self.assertEqual(llamado["motor"], "ollama")


if __name__ == "__main__":
    unittest.main(verbosity=2)
