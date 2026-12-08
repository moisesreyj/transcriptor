"""Pruebas del respaldo con restic (restic simulado; si restic está instalado, también uno real)."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import respaldo as mod  # noqa: E402

HORA = 3600


class ResticFalso:
    def __init__(self, existe=False, falla_backup=False):
        self.existe, self.falla_backup, self.llamadas = existe, falla_backup, []

    def __call__(self, cmd, env):
        self.llamadas.append((cmd[1:], env))
        orden = cmd[1]
        if orden == "cat":
            return subprocess.CompletedProcess(cmd, 0 if self.existe else mod.NO_EXISTE, "", "no existe")
        if orden == "init":
            self.existe = True
        if orden == "backup" and self.falla_backup:
            return subprocess.CompletedProcess(cmd, 1, "", "sin conexión")
        salida = json.dumps({"message_type": "summary", "files_new": 2, "files_changed": 0,
                             "total_files_processed": 5, "data_added": 1_500_000})
        return subprocess.CompletedProcess(cmd, 0, salida if orden == "backup" else "", "")

    def ordenes(self):
        return [c[0] for c, _ in self.llamadas]


class PruebasRespaldo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.tmp / "entrada"
        self.cfg["carpeta_salida"] = self.tmp / "salida"
        self.cfg["obsidian"].update(activo=True, boveda=str(self.tmp / "boveda"))
        self.cfg["respaldo"].update(activo=True, repositorio=str(self.tmp / "repo"),
                                    clave_archivo=str(self.tmp / "clave" / "respaldo.clave"))
        for carpeta in ("entrada", "salida", "boveda"):
            (self.tmp / carpeta).mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_crea_clave_y_repositorio_y_respalda_lo_que_existe(self):
        restic = ResticFalso()
        r = mod.Respaldo(self.cfg, ejecutar=restic)
        self.assertTrue(r.hacer(ahora=1000))
        self.assertEqual(restic.ordenes(), ["cat", "init", "backup", "forget"])
        self.assertGreater(len((self.tmp / "clave" / "respaldo.clave").read_text()), 30)
        backup, env = restic.llamadas[2]
        self.assertEqual(env["RESTIC_REPOSITORY"], str(self.tmp / "repo"))
        for carpeta in ("entrada", "salida", "boveda"):
            self.assertIn(str((self.tmp / carpeta).resolve()), backup)
        self.assertNotIn(str((self.tmp / "audios").resolve()), backup)  # no existe: no se pasa
        self.assertIn("--keep-monthly", restic.llamadas[3][0])
        # La segunda vez no se vuelve a crear nada
        restic.llamadas.clear()
        self.assertTrue(r.hacer(ahora=2000))
        self.assertEqual(restic.ordenes(), ["cat", "backup", "forget"])

    def test_cada_cuanto_y_reintento_tras_fallo(self):
        restic = ResticFalso(existe=True, falla_backup=True)
        r = mod.Respaldo(self.cfg, ejecutar=restic)
        self.assertTrue(r.toca(ahora=100 * HORA))
        self.assertFalse(r.hacer(ahora=100 * HORA))
        self.assertFalse(r.toca(ahora=100.5 * HORA))   # espera una hora antes de reintentar
        self.assertTrue(r.toca(ahora=101 * HORA))
        restic.falla_backup = False
        self.assertTrue(r.hacer(ahora=101 * HORA))
        self.assertFalse(r.toca(ahora=124 * HORA))     # cada 24 h
        self.assertTrue(r.toca(ahora=125 * HORA))

    def test_inactivo_no_toca(self):
        self.cfg["respaldo"]["activo"] = False
        self.assertFalse(mod.Respaldo(self.cfg, ejecutar=ResticFalso()).toca())

    @unittest.skipUnless(shutil.which("restic"), "restic no está en el PATH")
    def test_respaldo_real(self):
        (self.tmp / "salida" / "nota.md").write_text("hola", encoding="utf-8")
        r = mod.Respaldo(self.cfg)
        self.assertTrue(r.hacer())
        self.assertEqual(len(r.fotos()), 1)


if __name__ == "__main__":
    unittest.main()
