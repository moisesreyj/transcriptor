"""Pruebas de la limpieza: los audios procesados salen de la entrada (y del celular) y quedan archivados."""
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_obsidian import MotorFalso  # noqa: E402

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import limpieza  # noqa: E402
from transcriptor.proceso import Procesador  # noqa: E402

DIA = 86400


class PruebasLimpieza(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["grabadora"]["activo"] = False
        self.cfg["resumen"]["activo"] = False
        self.cfg["limpieza"]["archivar_tras_dias"] = 7
        self.celular = self.cfg["carpeta_entrada"] / "celular"
        self.celular.mkdir(parents=True)
        self.p = Procesador(self.cfg, motor=MotorFalso())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def audio(self, nombre, hace_dias=0, carpeta=None):
        ruta = (carpeta or self.celular) / nombre
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(nombre.encode())
        t = time.time() - hace_dias * DIA
        os.utime(ruta, (t, t))
        return ruta

    def test_archiva_solo_lo_procesado_y_antiguo(self):
        viejo = self.audio("viejo.m4a", hace_dias=10)
        nuevo = self.audio("nuevo.m4a", hace_dias=1)
        sin_procesar = self.audio("pendiente.m4a", hace_dias=10)
        oculto = self.audio("borrado.m4a", hace_dias=10, carpeta=self.celular / ".trash")
        for r in (viejo, nuevo):
            self.p.procesar(r)

        movidos = limpieza.archivar_procesados(self.p)
        archivo = self.tmp / "audios"
        self.assertEqual(movidos, [archivo / "celular" / "viejo.m4a"])
        self.assertFalse(viejo.exists())  # sale de la carpeta de Syncthing: se borra del celular
        self.assertEqual(movidos[0].read_bytes(), b"viejo.m4a")
        self.assertTrue(nuevo.exists())  # aún no cumple la semana
        self.assertTrue(sin_procesar.exists())  # nunca se mueve algo sin procesar
        self.assertTrue(oculto.exists())

        # Una semana después también sale el nuevo; con el mismo nombre no se sobrescribe
        self.audio("viejo.m4a", hace_dias=10)
        self.p.procesar(self.celular / "viejo.m4a")
        movidos = limpieza.archivar_procesados(self.p, ahora=time.time() + 7 * DIA)
        self.assertEqual(sorted(p.name for p in movidos), ["nuevo.m4a", "viejo_2.m4a"])

    def test_copia_reciente_de_grabacion_vieja_espera(self):
        # La app de Android copia con la fecha de hoy una grabación Sony de hace un mes
        r = self.audio("261101_0900.mp3", hace_dias=1, carpeta=self.cfg["carpeta_entrada"] / "celular")
        self.p.procesar(r)
        self.assertEqual(limpieza.archivar_procesados(self.p), [])

    def test_desactivado(self):
        self.cfg["limpieza"]["archivar_tras_dias"] = 0
        r = self.audio("viejo.m4a", hace_dias=30)
        self.p.procesar(r)
        self.assertEqual(limpieza.archivar_procesados(self.p), [])
        self.assertTrue(r.exists())


if __name__ == "__main__":
    unittest.main()
