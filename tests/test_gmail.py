"""Pruebas de los correos de Gmail en la bóveda (API simulada, sin internet)."""
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import gmail as mod  # noqa: E402


def b64(texto: str) -> str:
    return base64.urlsafe_b64encode(texto.encode("utf-8")).decode().rstrip("=")


def correo(msg_id, asunto="Reunión del lunes", ms=1_765_000_000_000, plano="Hola,\r\nnos vemos el lunes.",
           html=None, adjunto=None):
    partes = []
    if plano is not None:
        partes.append({"mimeType": "text/plain", "body": {"data": b64(plano)}})
    if html is not None:
        partes.append({"mimeType": "text/html", "body": {"data": b64(html)}})
    if adjunto:
        partes.append({"mimeType": "application/pdf", "filename": adjunto, "body": {"attachmentId": "x"}})
    return {
        "id": msg_id, "internalDate": str(ms), "labelIds": ["INBOX", "UNREAD"], "snippet": "resumen",
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [{"name": "Subject", "value": asunto},
                        {"name": "From", "value": "Ana Gómez <ana@ejemplo.com>"},
                        {"name": "To", "value": "yo@ejemplo.com, Luis <luis@ejemplo.com>"}],
            "parts": [{"mimeType": "multipart/alternative", "parts": partes}],
        },
    }


class Respuesta:
    def __init__(self, datos, codigo=200):
        self.datos, self.status_code = datos, codigo

    def json(self):
        return self.datos

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class SesionFalsa:
    def __init__(self, correos):
        self.correos = {c["id"]: c for c in correos}
        self.consultas = []

    def get(self, url, params=None, timeout=None):
        if url.endswith("/messages"):
            self.consultas.append(params["q"])
            # Gmail devuelve del más nuevo al más viejo
            return Respuesta({"messages": [{"id": i} for i in reversed(list(self.correos))]})
        msg_id = url.rsplit("/", 1)[1]
        return Respuesta(self.correos[msg_id]) if msg_id in self.correos else Respuesta({}, 404)


class PruebasLeerCorreo(unittest.TestCase):
    def test_texto_plano(self):
        self.assertEqual(mod.texto_de(correo("1")), "Hola,\nnos vemos el lunes.")

    def test_html_si_no_hay_texto_plano(self):
        html = ("<html><head><style>p{color:red}</style></head><body><p>Hola&nbsp;Ana</p>"
                "<div>Segunda <b>línea</b></div><script>x()</script></body></html>")
        self.assertEqual(mod.texto_de(correo("1", plano=None, html=html)), "Hola Ana\n\nSegunda línea")

    def test_nota(self):
        nombre, contenido, fecha = mod.nota_de(correo("abc123", asunto="Re: [Proyecto] ¿Fecha?", adjunto="acta.pdf"))
        self.assertTrue(nombre.endswith("Re Proyecto ¿Fecha"), nombre)
        self.assertTrue(nombre.startswith(f"{fecha:%Y-%m-%d %H%M}"))
        self.assertIn("tipo: correo", contenido)
        self.assertIn('de: "Ana Gómez <ana@ejemplo.com>"', contenido)
        self.assertIn('  - "Luis <luis@ejemplo.com>"', contenido)
        self.assertIn("gmail_id: abc123", contenido)
        self.assertIn("**Adjuntos:** acta.pdf", contenido)
        self.assertIn("nos vemos el lunes.", contenido)

    def test_recorta_correos_largos(self):
        _, contenido, _ = mod.nota_de(correo("1", plano="x" * (mod.MAX_CUERPO + 500)))
        self.assertIn("[... correo recortado ...]", contenido)


class PruebasSincronizar(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        raiz = Path(self.tmp.name)
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_salida"] = raiz / "salida"
        self.cfg["obsidian"].update(activo=True, boveda=str(raiz / "boveda"))
        self.cfg["gmail"]["activo"] = True
        self.carpeta = raiz / "boveda" / "Correos"

    def tearDown(self):
        self.tmp.cleanup()

    def test_trae_y_no_repite(self):
        s = SesionFalsa([correo("a", "Uno", ms=1_765_000_000_000), correo("b", "Dos", ms=1_765_000_600_000)])
        g = mod.Gmail(self.cfg)
        nuevas = g.sincronizar(s)
        self.assertEqual([p.parent for p in nuevas], [self.carpeta] * 2)
        self.assertTrue(nuevas[0].name.endswith(" Uno.md"))  # del más viejo al más nuevo
        self.assertIn("newer_than:30d", s.consultas[0])
        self.assertIn("-category:promotions", s.consultas[0])
        self.assertEqual(g.sincronizar(s), [])
        self.assertRegex(s.consultas[1], r"after:\d+")
        s.correos["c"] = correo("c", "Tres", ms=1_765_001_000_000)
        self.assertEqual(len(g.sincronizar(s)), 1)
        self.assertEqual(len(list(self.carpeta.glob("*.md"))), 3)

    def test_con_tope_sigue_en_la_proxima_vuelta(self):
        self.cfg["gmail"]["max_por_vuelta"] = 2
        s = SesionFalsa([correo(x, x, ms=1_765_000_000_000 + i * 600_000) for i, x in enumerate("abc")])
        g = mod.Gmail(self.cfg)
        ruta = self.cfg["carpeta_salida"] / ".gmail.json"
        self.assertEqual(len(g.sincronizar(s)), 2)
        self.assertNotIn("ultima", json.loads(ruta.read_text(encoding="utf-8")))
        self.assertEqual(len(g.sincronizar(s)), 1)
        self.assertIn("newer_than:30d", s.consultas[1])  # misma búsqueda: faltaba el más viejo
        self.assertIn("ultima", json.loads(ruta.read_text(encoding="utf-8")))
        self.assertEqual(len(list(self.carpeta.glob("*.md"))), 3)

    def test_mismo_asunto_y_minuto(self):
        s = SesionFalsa([correo("aaaaaa1", "Igual"), correo("bbbbbb2", "Igual")])
        mod.Gmail(self.cfg).sincronizar(s)
        self.assertEqual(len(list(self.carpeta.glob("*.md"))), 2)

    def test_borrado_entre_lista_y_lectura(self):
        class SinA(SesionFalsa):
            def get(self, url, params=None, timeout=None):
                if url.endswith("/messages"):
                    return Respuesta({"messages": [{"id": "a"}]})
                return super().get(url, params, timeout)

        s = SinA([])
        self.assertEqual(mod.Gmail(self.cfg).sincronizar(s), [])
        estado = json.loads((self.cfg["carpeta_salida"] / ".gmail.json").read_text(encoding="utf-8"))
        self.assertIn("a", estado["ids"])

    def test_reintenta_si_google_limita(self):
        class Lenta(SesionFalsa):
            veces = 0

            def get(self, url, params=None, timeout=None):
                if not url.endswith("/messages") and Lenta.veces < 2:
                    Lenta.veces += 1
                    r = Respuesta({}, 403)
                    r.text = '{"reason": "rateLimitExceeded"}'
                    return r
                return super().get(url, params, timeout)

        g = mod.Gmail(self.cfg)
        esperas = []
        g.dormir = esperas.append
        self.assertEqual(len(g.sincronizar(Lenta([correo("a")]))), 1)
        self.assertEqual(esperas, [2, 5])

    def test_si_falla_a_mitad_guarda_lo_traido(self):
        class Corta(SesionFalsa):
            def get(self, url, params=None, timeout=None):
                if url.endswith("/b"):
                    return Respuesta({}, 500)
                return super().get(url, params, timeout)

        s = Corta([correo("a", "Uno", ms=1_765_000_000_000), correo("b", "Dos", ms=1_765_000_600_000)])
        g = mod.Gmail(self.cfg)
        g.dormir = lambda _: None
        with self.assertRaises(RuntimeError):
            g.sincronizar(s)
        estado = json.loads((self.cfg["carpeta_salida"] / ".gmail.json").read_text(encoding="utf-8"))
        self.assertEqual(estado["ids"], ["a"])
        self.assertNotIn("ultima", estado)  # la próxima vez vuelve a buscar desde el principio
        self.assertEqual(len(list(self.carpeta.glob("*.md"))), 1)

    def test_sin_autorizar(self):
        g = mod.Gmail(self.cfg, crear_sesion=lambda: None)
        with self.assertRaises(PermissionError):
            g.sincronizar()

    def test_sin_internet_no_es_falta_de_permiso(self):
        """Al despertar el PC sin red, renovar el permiso falla: no hay que pedir que se autorice."""
        from unittest import mock

        from google.auth import exceptions
        from google.oauth2.credentials import Credentials

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "gmail_token.json").write_text(json.dumps({
                "token": "viejo", "refresh_token": "r", "client_id": "c", "client_secret": "s",
                "expiry": "2020-01-01T00:00:00Z"}), encoding="utf-8")
            with mock.patch.object(mod, "carpeta_credenciales", return_value=Path(tmp)):
                with mock.patch.object(Credentials, "refresh", side_effect=exceptions.TransportError("sin red")):
                    with self.assertRaises(exceptions.TransportError):
                        mod.sesion()
                with mock.patch.object(Credentials, "refresh", side_effect=exceptions.RefreshError("invalid_grant")):
                    self.assertIsNone(mod.sesion())

    def test_sin_boveda_no_esta_activo(self):
        self.cfg["obsidian"]["activo"] = False
        self.assertFalse(mod.Gmail(self.cfg).activo)

    def test_toca_cada_n_minutos(self):
        g = mod.Gmail(self.cfg)
        self.assertTrue(g.toca(1_000_000))
        g._ultimo_intento = 1_000_000
        self.assertFalse(g.toca(1_000_000 + 60))
        self.assertTrue(g.toca(1_000_000 + 15 * 60))


if __name__ == "__main__":
    unittest.main()
