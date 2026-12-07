"""Pruebas de la importación desde la grabadora: una carpeta temporal hace de unidad USB."""
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor import __main__ as cli  # noqa: E402
from transcriptor import config as mod_config  # noqa: E402
from transcriptor import grabadora  # noqa: E402

FECHA = 1765000000  # fecha fija de "grabación"


class PruebasGrabadora(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        # Estructura de una Sony ICD-PX470
        self.usb = self.tmp / "usb"
        self.rec = self.usb / "REC_FILE" / "FOLDER01"
        self.rec.mkdir(parents=True)
        (self.usb / "MUSIC").mkdir()
        (self.usb / "MUSIC" / "cancion.mp3").write_bytes(b"musica")
        self.grabar("261206_1030.mp3", b"reunion")
        self.grabar("261206_1500.mp3", b"clase de derecho")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def grabar(self, nombre, datos, carpeta=None):
        ruta = (carpeta or self.rec) / nombre
        ruta.write_bytes(datos)
        os.utime(ruta, (FECHA, FECHA))
        return ruta

    def test_copia_solo_grabaciones_y_conserva_fecha(self):
        imp = grabadora.Importador(self.cfg)
        nuevos = imp.importar(self.usb)
        self.assertEqual([p.name for p in nuevos], ["261206_1030.mp3", "261206_1500.mp3"])
        self.assertTrue(all(p.parent == self.cfg["carpeta_entrada"] / "grabadora" for p in nuevos))
        self.assertEqual(nuevos[0].read_bytes(), b"reunion")
        self.assertEqual(int(nuevos[0].stat().st_mtime), FECHA)  # la carpeta de salida usa esta fecha
        self.assertEqual(list((self.cfg["carpeta_entrada"] / "grabadora").glob(".*")), [])  # sin .parcial
        self.assertTrue((self.rec / "261206_1030.mp3").exists())  # por defecto no borra

    def test_no_copia_dos_veces(self):
        imp = grabadora.Importador(self.cfg)
        imp.importar(self.usb)
        self.assertEqual(imp.importar(self.usb), [])
        self.grabar("261207_0900.mp3", b"nueva")
        self.assertEqual([p.name for p in imp.importar(self.usb)], ["261207_0900.mp3"])

    def test_nombre_repetido_no_sobrescribe(self):
        imp = grabadora.Importador(self.cfg)
        imp.importar(self.usb)
        otra = self.usb / "REC_FILE" / "FOLDER02"
        otra.mkdir()
        self.grabar("261206_1030.mp3", b"otra grabacion", otra)
        nuevos = imp.importar(self.usb)
        self.assertEqual([p.name for p in nuevos], ["261206_1030_2.mp3"])
        self.assertEqual((imp.entrada / "261206_1030.mp3").read_bytes(), b"reunion")

    def test_borrar_tras_copiar(self):
        self.cfg["grabadora"]["borrar_tras_copiar"] = True
        grabadora.Importador(self.cfg).importar(self.usb)
        self.assertEqual(list(self.rec.iterdir()), [])
        self.assertTrue((self.usb / "MUSIC" / "cancion.mp3").exists())

    def test_borrar_tras_dias(self):
        self.cfg["grabadora"]["borrar_tras_dias"] = 7
        imp = grabadora.Importador(self.cfg)
        imp.importar(self.usb)
        self.assertTrue((self.rec / "261206_1030.mp3").exists())  # recién copiadas: no se borran aún
        reciente = self.grabar("261207_0900.mp3", b"de hoy")
        os.utime(reciente, None)  # grabada hoy
        nuevos = imp.importar(self.usb)
        self.assertEqual([p.name for p in nuevos], ["261207_0900.mp3"])
        self.assertEqual(sorted(p.name for p in self.rec.iterdir()), ["261207_0900.mp3"])  # viejas: borradas
        self.assertTrue((imp.entrada / "261206_1030.mp3").exists())  # la copia sigue en el PC
        self.assertTrue((self.usb / "MUSIC" / "cancion.mp3").exists())
        imp.importar(self.usb)
        self.assertTrue(reciente.exists())  # la de hoy espera su semana

    def test_lo_ya_procesado_no_se_copia(self):
        imp = grabadora.Importador(self.cfg, ya_procesado=lambda r: r.name == "261206_1030.mp3")
        self.assertEqual([p.name for p in imp.importar(self.usb)], ["261206_1500.mp3"])
        self.assertEqual(imp.importar(self.usb), [])

    def test_copia_interrumpida_se_reintenta(self):
        imp = grabadora.Importador(self.cfg)
        real = shutil.copy2
        llamadas = []

        def falla_la_segunda(origen, destino):
            llamadas.append(origen)
            if len(llamadas) == 2:
                Path(destino).write_bytes(b"a medias")
                raise OSError("dispositivo desconectado")
            return real(origen, destino)

        with mock.patch.object(grabadora.shutil, "copy2", falla_la_segunda), self.assertLogs("transcriptor", "ERROR"):
            self.assertEqual(len(imp.importar(self.usb)), 1)
        self.assertEqual(sorted(p.name for p in imp.entrada.iterdir()), ["261206_1030.mp3"])  # sin restos
        self.assertEqual([p.name for p in imp.importar(self.usb)], ["261206_1500.mp3"])

    def test_aviso_si_no_esta_la_carpeta(self):
        self.cfg["grabadora"]["carpeta"] = "OTRA"
        with self.assertLogs("transcriptor", "WARNING"):
            self.assertEqual(grabadora.Importador(self.cfg).importar(self.usb), [])

    def test_reconoce_la_etiqueta(self):
        imp = grabadora.Importador(self.cfg)
        self.assertTrue(imp.es_grabadora("", "SONY  IC RECORDER"))  # la PX470 no tiene etiqueta de unidad
        self.assertTrue(imp.es_grabadora("ic recorder "))
        self.assertFalse(imp.es_grabadora("", "Kingston DataTraveler"))
        self.assertFalse(imp.es_grabadora("", ""))
        sd = self.tmp / "sd"
        unidades = [(self.tmp / "otra", "MI USB", "Kingston DataTraveler"),
                    (self.usb, "", "SONY IC RECORDER"), (sd, "", "SONY IC RECORDER")]
        with mock.patch.object(grabadora, "unidades", return_value=unidades):
            self.assertEqual(imp.buscar(), [self.usb, sd])

    def test_microsd_en_private_sony(self):
        sd = self.usb / "PRIVATE" / "SONY" / "REC_FILE" / "FOLDER01"
        sd.mkdir(parents=True)
        self.grabar("261206_1800.mp3", b"desde la tarjeta", sd)
        nombres = [p.name for p in grabadora.Importador(self.cfg).importar(self.usb)]
        self.assertIn("261206_1800.mp3", nombres)

    def test_detecta_conexion_y_reconexion(self):
        imp = grabadora.Importador(self.cfg)
        conectada = []
        importados = []
        detener = threading.Event()
        with mock.patch.object(grabadora, "unidades", side_effect=lambda: list(conectada)):
            hilo = threading.Thread(
                target=grabadora.vigilar_conexiones, args=(imp, 0.02, detener, importados.append), daemon=True
            )
            hilo.start()
            time.sleep(0.1)
            self.assertEqual(importados, [])
            conectada.append((self.usb, "", "SONY IC RECORDER"))
            _esperar(lambda: len(importados) == 1)
            time.sleep(0.1)
            self.assertEqual(len(importados), 1)  # mientras siga conectada no repite
            conectada.clear()
            time.sleep(0.1)
            self.grabar("261207_0900.mp3", b"nueva")
            conectada.append((self.usb, "", "SONY IC RECORDER"))
            _esperar(lambda: len(importados) == 2)
            detener.set()
            hilo.join(1)
        self.assertEqual(len(importados[0]), 2)
        self.assertEqual([p.name for p in importados[1]], ["261207_0900.mp3"])

    def test_comando_importar_desde_carpeta(self):
        config_yaml = self.tmp / "config.yaml"
        config_yaml.write_text(
            f"carpeta_entrada: '{self.cfg['carpeta_entrada'].as_posix()}'\n"
            f"carpeta_salida: '{self.cfg['carpeta_salida'].as_posix()}'\n",
            encoding="utf-8",
        )
        celular = self.tmp / "celular"
        celular.mkdir()
        self.grabar("nota_de_voz.m4a", b"idea", celular)
        codigo = cli.main(["--config", str(config_yaml), "importar", str(celular), "--solo-copiar"])
        self.assertEqual(codigo, 0)
        self.assertTrue((self.cfg["carpeta_entrada"] / "grabadora" / "nota_de_voz.m4a").exists())

    @unittest.skipUnless(sys.platform == "win32", "solo Windows")
    def test_unidades_en_windows(self):
        lista = grabadora.unidades()
        self.assertTrue(lista)
        self.assertTrue(all(isinstance(r, Path) and isinstance(e, str) and isinstance(d, str) for r, e, d in lista))


def _esperar(condicion, maximo=3.0):
    fin = time.time() + maximo
    while time.time() < fin:
        if condicion():
            return
        time.sleep(0.01)
    raise AssertionError("no se cumplió a tiempo")


if __name__ == "__main__":
    unittest.main()
