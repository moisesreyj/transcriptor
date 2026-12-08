"""Pruebas de los avisos para el celular (archivo .avisos/avisos.json en la bóveda)."""
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import test_semanal  # noqa: E402

from transcriptor import avisos as mod  # noqa: E402
from transcriptor import semanal  # noqa: E402


class PruebasArchivo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_ids_crecientes_ruta_relativa_y_tope(self):
        a = mod.Avisos(self.tmp)
        primero = a.agregar("Uno", nota=self.tmp / "Grabaciones" / "Nota uno.md")
        segundo = a.agregar("Dos", nota="Preguntas.md")
        self.assertGreater(segundo["id"], primero["id"])
        self.assertEqual(primero["nota"], "Grabaciones/Nota uno")
        self.assertEqual(segundo["nota"], "Preguntas")
        self.assertEqual(a.agregar("Fuera", nota=Path("C:/otra/cosa.md").resolve())["nota"], "")
        for i in range(mod.MAX_AVISOS + 5):
            a.agregar(f"n{i}")
        avisos = a.leer()
        self.assertEqual(len(avisos), mod.MAX_AVISOS)
        self.assertEqual(avisos[-1]["titulo"], f"n{mod.MAX_AVISOS + 4}")
        self.assertFalse((self.tmp / ".avisos" / "avisos.tmp").exists())


class PruebasEventos(unittest.TestCase):
    setUp = test_semanal.PruebasSemanal.setUp
    tearDown = test_semanal.PruebasSemanal.tearDown

    def avisos(self):
        return mod.Avisos(self.boveda).leer()

    def test_grabaciones_y_semana_nueva_una_sola_vez(self):
        grabaciones = [a for a in self.avisos() if a["tipo"] == "grabacion"]
        self.assertEqual(len(grabaciones), 3)
        self.assertTrue(grabaciones[0]["nota"].startswith("Grabaciones/2026-11-30 0900 "))
        self.assertTrue((self.boveda / f'{grabaciones[0]["nota"]}.md').exists())
        self.assertEqual(grabaciones[0]["texto"], "Ya está el resumen.")

        s = semanal.Semanal(self.p)
        s.revisar(ahora=datetime(2026, 12, 6, 21))
        semanas = [a for a in self.avisos() if a["tipo"] == "semana"]
        self.assertEqual([(a["texto"], a["nota"]) for a in semanas],
                         [("Semana del 30 de noviembre al 6 de diciembre de 2026", "Semanas/2026-W49")])
        # Llega tarde una grabación de esa semana: se actualiza el resumen, pero sin otro aviso
        audio = self.cfg["carpeta_entrada"] / "261205_1500.mp3"
        audio.write_bytes(b"tarde")
        self.p.procesar(audio)
        self.assertEqual(s.revisar(ahora=datetime(2026, 12, 7, 9)), ["2026-W49"])
        self.assertEqual(len([a for a in self.avisos() if a["tipo"] == "semana"]), 1)

    def test_pregunta_respondida(self):
        self.p.config["obsidian"]["espera_pregunta"] = 0
        self.p.responder_preguntas()  # crea la nota vacía: sin aviso
        nota = self.boveda / "Preguntas.md"
        nota.write_text(nota.read_text(encoding="utf-8").replace("Pregunta:\n", "Pregunta: ¿qué vimos?\n", 1),
                        encoding="utf-8")
        self.p.responder_preguntas()
        preguntas = [a for a in self.avisos() if a["tipo"] == "pregunta"]
        self.assertEqual(len(preguntas), 1)
        self.assertEqual(preguntas[0]["nota"], "Preguntas")


class PruebasAlertas(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = {"carpeta_salida": self.tmp / "salida",
                    "obsidian": {"activo": True, "boveda": str(self.tmp / "boveda")}}
        self.alertas = mod.Alertas(self.cfg)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def titulos(self):
        return [a["titulo"] for a in mod.Avisos(self.tmp / "boveda").leer()]

    def test_no_repite_y_avisa_al_resolver(self):
        H = 3600
        self.assertTrue(self.alertas.alertar("disco", "Poco espacio", "x", ahora=100 * H))
        self.assertFalse(self.alertas.alertar("disco", "Poco espacio", "x", ahora=110 * H))
        self.assertTrue(self.alertas.alertar("disco", "Poco espacio", "x", ahora=125 * H))  # un día después
        self.assertTrue(self.alertas.resolver("disco", "Ya hay espacio"))
        self.assertFalse(self.alertas.resolver("disco", "Ya hay espacio"))  # nada abierto: sin aviso
        self.assertEqual(self.titulos(), ["Poco espacio", "Poco espacio", "Ya hay espacio"])
        self.assertEqual(mod.Avisos(self.tmp / "boveda").leer()[0]["tipo"], "alerta")

    def test_explicar(self):
        class AuthenticationError(Exception):
            pass

        self.assertEqual(mod.explicar(AuthenticationError("401"))[0], "claude")
        self.assertEqual(mod.explicar(Exception("Your credit balance is too low"))[0], "claude")
        self.assertEqual(mod.explicar(ValueError("archivo dañado\ndetalle"))[1], "archivo dañado")
        self.assertEqual(mod.explicar(ValueError())[1], "ValueError")

    def test_respaldo_avisa_tras_dos_dias_sin_exito(self):
        from test_respaldo import ResticFalso

        from transcriptor import config as mod_config
        from transcriptor.respaldo import Respaldo

        cfg = mod_config.cargar(None)
        cfg.update(carpeta_salida=self.tmp / "salida", carpeta_entrada=self.tmp / "salida")
        cfg["obsidian"].update(activo=True, boveda=str(self.tmp / "boveda"))
        cfg["respaldo"].update(activo=True, repositorio=str(self.tmp / "repo"), clave_archivo=str(self.tmp / "clave"))
        (self.tmp / "salida").mkdir()
        restic = ResticFalso(existe=True)
        r = Respaldo(cfg, ejecutar=restic)
        H = 3600
        self.assertTrue(r.hacer(ahora=1000 * H))
        restic.falla_backup = True
        self.assertFalse(r.hacer(ahora=1030 * H))
        self.assertEqual(self.titulos(), [])                 # 30 h sin respaldo: aún no avisa
        self.assertFalse(r.hacer(ahora=1050 * H))
        self.assertEqual(self.titulos(), ["⚠️ El respaldo no se está haciendo"])
        restic.falla_backup = False
        self.assertTrue(r.hacer(ahora=1051 * H))
        self.assertEqual(self.titulos()[-1], "✅ El respaldo volvió a funcionar")


if __name__ == "__main__":
    unittest.main()
