"""Pruebas de los mensajes de WhatsApp y Teams en la bóveda."""
import json
import os
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import mensajes as mod  # noqa: E402

ANDROID = """8/12/26, 20:30 - Los mensajes y las llamadas están cifrados de extremo a extremo.
8/12/26, 20:30 - Mamá: Hola mijo
¿ya comiste?
8/12/26, 8:45 p. m. - Moisés: Sí, ya
9/12/26, 7:05 - Mamá: ‎imagen omitida
"""

IPHONE = """[13/12/26, 9:15:02] Juan: buenos días
[13/12/26, 9:16:40] Moisés: hola
"""

INGLES = """12/13/26, 9:15 PM - Juan: good night
"""


def ms(*partes):
    return int(datetime(*partes).timestamp() * 1000)


class PruebasLeer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def escribir(self, nombre, texto):
        ruta = self.dir / nombre
        ruta.write_text(texto, encoding="utf-8")
        return ruta

    def test_android_en_espanol(self):
        msgs = mod.leer_exportado(self.escribir("Chat de WhatsApp con Mamá.txt", ANDROID))
        self.assertEqual([m.chat for m in msgs], ["Mamá"] * 3)
        self.assertEqual(msgs[0].texto, "Hola mijo\n¿ya comiste?")
        self.assertEqual(msgs[0].momento, datetime(2026, 12, 8, 20, 30))
        self.assertEqual((msgs[1].de, msgs[1].momento), ("Moisés", datetime(2026, 12, 8, 20, 45)))
        self.assertEqual(msgs[2].texto, "imagen omitida")
        self.assertTrue(all(m.exportado for m in msgs))

    def test_iphone(self):
        msgs = mod.leer_exportado(self.escribir("WhatsApp Chat - Juan.txt", IPHONE))
        self.assertEqual([(m.de, m.momento) for m in msgs],
                         [("Juan", datetime(2026, 12, 13, 9, 15)), ("Moisés", datetime(2026, 12, 13, 9, 16))])
        self.assertEqual(msgs[0].chat, "Juan")

    def test_mes_primero(self):
        msgs = mod.leer_exportado(self.escribir("WhatsApp Chat with Juan.txt", INGLES))
        self.assertEqual(msgs[0].momento, datetime(2026, 12, 13, 21, 15))

    def test_zip(self):
        ruta = self.dir / "Chat de WhatsApp con Juan.zip"
        with zipfile.ZipFile(ruta, "w") as z:
            z.writestr("IMG-001.jpg", b"x")
            z.writestr("Chat de WhatsApp con Juan.txt", IPHONE)
        self.assertEqual(len(mod.leer_exportado(ruta)), 2)

    def test_notificaciones_ignora_linea_incompleta(self):
        linea = json.dumps({"app": "WhatsApp", "chat": "Mamá", "grupo": False, "de": "Mamá",
                            "texto": "hola", "ts": ms(2026, 12, 8, 20, 30, 12)})
        ruta = self.escribir("2026-12-08.jsonl", linea + "\n" + linea[:20])
        msgs = mod.leer_notificaciones(ruta)
        self.assertEqual(len(msgs), 1)
        self.assertFalse(msgs[0].exportado)

    def test_unir_prefiere_el_exportado(self):
        exportados = mod.leer_exportado(self.escribir("Chat de WhatsApp con Mamá.txt", ANDROID))
        avisado = mod.Mensaje("WhatsApp", "Mamá", "Mamá", "Hola mijo\n¿ya comiste?", datetime(2026, 12, 8, 20, 30, 40))
        nuevo = mod.Mensaje("WhatsApp", "Mamá", "Mamá", "¿y mañana?", datetime(2026, 12, 9, 21, 0, 5))
        todos = mod.unir([avisado, avisado, nuevo], exportados)
        self.assertEqual(len(todos), 4)
        self.assertEqual(todos[-1].texto, "¿y mañana?")


class PruebasVocesSueltas(unittest.TestCase):
    """Notas de voz que la app copia de la carpeta de WhatsApp, sin exportar el chat."""

    def aviso(self, chat, *hora, texto="🎤 Mensaje de voz (0:12)"):
        return mod.Mensaje("WhatsApp", chat, chat, texto, datetime(*hora))

    def test_asigna_al_aviso_mas_cercano(self):
        mama = self.aviso("Mamá", 2026, 12, 9, 7, 30, 5)
        juan = self.aviso("Juan", 2026, 12, 9, 9, 0, 0)
        texto = mod.Mensaje("WhatsApp", "Mamá", "Mamá", "hola", datetime(2026, 12, 9, 7, 30, 0))
        sueltos = [("PTT-20261209-WA0001.opus", datetime(2026, 12, 9, 7, 30, 9), None),
                   ("PTT-20261209-WA0002.opus", datetime(2026, 12, 9, 8, 59, 40), None)]
        self.assertEqual(mod.asignar_voces(sueltos, [texto, mama, juan]), [])
        self.assertEqual((mama.audio, juan.audio, texto.audio),
                         ("PTT-20261209-WA0001.opus", "PTT-20261209-WA0002.opus", ""))

    def test_sin_aviso_o_lejos_queda_sin_chat(self):
        mama = self.aviso("Mamá", 2026, 12, 9, 7, 30)
        sueltos = [("PTT-20261209-WA0001.opus", datetime(2026, 12, 9, 7, 40), None)]
        (suelto,) = mod.asignar_voces(sueltos, [mama])
        self.assertEqual(mama.audio, "")
        self.assertEqual((suelto.chat, suelto.audio, suelto.momento),
                         (mod.SIN_CHAT, "PTT-20261209-WA0001.opus", datetime(2026, 12, 9, 7, 40)))

    def test_dos_chats_a_la_vez_no_adivina(self):
        mama = self.aviso("Mamá", 2026, 12, 9, 7, 30, 0)
        juan = self.aviso("Juan", 2026, 12, 9, 7, 30, 4)
        sueltos = [("PTT-20261209-WA0001.opus", datetime(2026, 12, 9, 7, 30, 2), None)]
        self.assertEqual([m.chat for m in mod.asignar_voces(sueltos, [mama, juan])], [mod.SIN_CHAT])
        self.assertEqual((mama.audio, juan.audio), ("", ""))

    def test_dos_audios_del_mismo_chat(self):
        a = self.aviso("Mamá", 2026, 12, 9, 7, 30, 0)
        b = self.aviso("Mamá", 2026, 12, 9, 7, 30, 50)
        sueltos = [("PTT-20261209-WA0001.opus", datetime(2026, 12, 9, 7, 30, 3), None),
                   ("PTT-20261209-WA0002.opus", datetime(2026, 12, 9, 7, 30, 52), None)]
        self.assertEqual(mod.asignar_voces(sueltos, [a, b]), [])
        self.assertEqual((a.audio, b.audio), ("PTT-20261209-WA0001.opus", "PTT-20261209-WA0002.opus"))

    def test_aviso_en_ingles(self):
        self.assertTrue(mod.es_aviso_de_voz(self.aviso("Juan", 2026, 12, 9, 7, 30, texto="Voice message (0:03)")))
        self.assertFalse(mod.es_aviso_de_voz(self.aviso("Juan", 2026, 12, 9, 7, 30, texto="te mando un audio luego")))

    def test_hora_del_archivo(self):
        with tempfile.TemporaryDirectory() as tmp:
            ruta = Path(tmp) / "PTT-20261209-WA0001.opus"
            ruta.write_bytes(b"x")
            hora = datetime(2026, 12, 9, 7, 30, 9)
            os.utime(ruta, (hora.timestamp(), hora.timestamp()))
            self.assertEqual(mod.hora_de_audio(ruta, {}), (hora, hora.date()))
            # La que anotó la app manda sobre la fecha de modificación (que cambia al copiar)
            otra = datetime(2026, 12, 9, 21, 0)
            self.assertEqual(mod.hora_de_audio(ruta, {ruta.name: otra}), (otra, otra.date()))
            # Si no coincide con la fecha del nombre, solo se sabe el día
            self.assertEqual(mod.hora_de_audio(ruta, {ruta.name: datetime(2026, 12, 20, 8, 0)}),
                             (None, datetime(2026, 12, 9).date()))


class PruebasBoveda(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        raiz = Path(self.tmp.name)
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = raiz / "entrada"
        self.cfg["carpeta_salida"] = raiz / "salida"
        self.cfg["obsidian"].update(activo=True, boveda=str(raiz / "boveda"))
        self.celular = raiz / "entrada" / "celular"
        (self.celular / "mensajes").mkdir(parents=True)
        (self.celular / "whatsapp").mkdir()
        self.notas = raiz / "boveda" / "Mensajes"

    def tearDown(self):
        self.tmp.cleanup()

    def anotar(self, **m):
        ruta = self.celular / "mensajes" / "2026-12-09.jsonl"
        with open(ruta, "a", encoding="utf-8") as f:
            f.write(json.dumps(m) + "\n")

    def test_notas_por_chat_y_dia(self):
        (self.celular / "whatsapp" / "Chat de WhatsApp con Mamá.txt").write_text(ANDROID, encoding="utf-8")
        self.anotar(app="Teams", chat="Proyecto X", grupo=True, de="Ana", texto="¿Revisaste?", ts=ms(2026, 12, 9, 10, 0))
        me = mod.Mensajes(self.cfg)
        cambiadas = me.revisar()
        nombres = sorted(p.relative_to(self.notas).as_posix() for p in cambiadas)
        self.assertEqual(nombres, ["Teams/Proyecto X/Proyecto X 2026-12-09.md",
                                   "WhatsApp/Mamá/Mamá 2026-12-08.md", "WhatsApp/Mamá/Mamá 2026-12-09.md"])
        texto = (self.notas / "WhatsApp/Mamá/Mamá 2026-12-08.md").read_text(encoding="utf-8")
        self.assertIn("tipo: mensajes", texto)
        self.assertIn("- **20:30** Mamá: Hola mijo\n  ¿ya comiste?", texto)
        self.assertIn('  - "Moisés"', texto)
        # Sin cambios en el celular no se vuelve a leer nada
        self.assertEqual(me.revisar(), [])
        # Un mensaje nuevo solo cambia la nota de ese día
        self.anotar(app="WhatsApp", chat="Mamá", grupo=False, de="Mamá", texto="¿vienes?", ts=ms(2026, 12, 9, 18, 0))
        self.assertEqual([p.name for p in me.revisar()], ["Mamá 2026-12-09.md"])

    def test_notas_de_voz(self):
        chat = ANDROID + "9/12/26, 7:30 - Mamá: ‎PTT-20261209-WA0003.opus (archivo adjunto)\n"
        (self.celular / "whatsapp" / "Chat de WhatsApp con Mamá.txt").write_text(chat, encoding="utf-8")
        (self.celular / "whatsapp" / "audios").mkdir()
        (self.celular / "whatsapp" / "audios" / "PTT-20261209-WA0003.opus").write_bytes(b"audio")
        me = mod.Mensajes(self.cfg)
        me.revisar()
        nota = self.notas / "WhatsApp/Mamá/Mamá 2026-12-09.md"
        self.assertIn("> 🎤 *(transcribiendo...)*", nota.read_text(encoding="utf-8"))
        self.assertEqual(me.pendientes, ["PTT-20261209-WA0003.opus"])

        class Motor:
            llamadas = []

            def transcribir(self, ruta):
                Motor.llamadas.append(Path(ruta).name)
                return type("T", (), {"texto": " Mijo, ¿vienes\na almorzar? "})()

        self.assertEqual(me.transcribir_pendientes(Motor()), 1)
        self.assertEqual([p.name for p in me.revisar()], ["Mamá 2026-12-09.md"])
        self.assertIn("  > 🎤 Mijo, ¿vienes a almorzar?", nota.read_text(encoding="utf-8"))
        self.assertEqual(me.pendientes, [])
        # Ya transcrita, no se vuelve a transcribir
        me.revisar(forzar=True)
        self.assertEqual(me.transcribir_pendientes(Motor()), 0)
        self.assertEqual(Motor.llamadas, ["PTT-20261209-WA0003.opus"])

    def test_nota_de_voz_dentro_del_zip(self):
        with zipfile.ZipFile(self.celular / "whatsapp" / "Chat de WhatsApp con Juan.zip", "w") as z:
            z.writestr("Chat de WhatsApp con Juan.txt", "[13/12/26, 9:15:02] Juan: <adjunto: 00000012-AUDIO.opus>\n")
            z.writestr("00000012-AUDIO.opus", b"audio")
        me = mod.Mensajes(self.cfg)
        me.revisar()
        vistos = []

        class Motor:
            def transcribir(self, ruta):
                vistos.append(Path(ruta).read_bytes())
                return type("T", (), {"texto": "hola"})()

        me.transcribir_pendientes(Motor())
        self.assertEqual(vistos, [b"audio"])
        me.revisar()
        self.assertIn("> 🎤 hola", (self.notas / "WhatsApp/Juan/Juan 2026-12-13.md").read_text(encoding="utf-8"))

    def test_las_notas_de_voz_no_son_grabaciones(self):
        from transcriptor.vigilante import es_audio

        entrada = self.cfg["carpeta_entrada"]
        self.assertFalse(es_audio(self.celular / "whatsapp" / "audios" / "PTT-1.opus", entrada))
        self.assertTrue(es_audio(self.celular / "Grabación 1.m4a", entrada))

    def audio_suelto(self, nombre, hora):
        """Lo que hace la app: copia el audio y anota su hora original en notas_de_voz.jsonl."""
        carpeta = self.celular / "whatsapp" / "audios"
        carpeta.mkdir(exist_ok=True)
        (carpeta / nombre).write_bytes(b"audio")
        with open(carpeta / mod.INDICE, "a", encoding="utf-8") as f:
            f.write(json.dumps({"archivo": nombre, "ts": ms(*hora)}) + "\n")

    def test_notas_de_voz_sin_exportar(self):
        self.anotar(app="WhatsApp", chat="Mamá", grupo=False, de="Mamá", texto="🎤 Mensaje de voz (0:12)",
                    ts=ms(2026, 12, 9, 7, 30, 4))
        self.audio_suelto("PTT-20261209-WA0001.opus", (2026, 12, 9, 7, 30, 10))
        self.audio_suelto("PTT-20261209-WA0002.opus", (2026, 12, 9, 22, 15, 0))  # una que envié yo
        me = mod.Mensajes(self.cfg)
        me.revisar()
        self.assertEqual(me.pendientes, ["PTT-20261209-WA0001.opus", "PTT-20261209-WA0002.opus"])

        class Motor:
            def transcribir(self, ruta):
                return type("T", (), {"texto": f"texto de {Path(ruta).stem[-6:]}"})()

        me.transcribir_pendientes(Motor())
        me.revisar()
        mama = (self.notas / "WhatsApp/Mamá/Mamá 2026-12-09.md").read_text(encoding="utf-8")
        self.assertIn("- **07:30** Mamá: 🎤 Mensaje de voz (0:12)\n  > 🎤 texto de WA0001", mama)
        sin_chat = (self.notas / f"WhatsApp/{mod.SIN_CHAT}/{mod.SIN_CHAT} 2026-12-09.md").read_text(encoding="utf-8")
        self.assertIn("- **22:15** Nota de voz (PTT-20261209-WA0002.opus)\n  > 🎤 texto de WA0002", sin_chat)
        self.assertNotIn("WA0001", sin_chat)

    def test_no_duplica_las_del_chat_exportado(self):
        # Llegó como notificación, la app copió el audio y después se exportó el chat con archivos
        self.anotar(app="WhatsApp", chat="Mamá", grupo=False, de="Mamá", texto="🎤 Mensaje de voz (0:12)",
                    ts=ms(2026, 12, 9, 7, 30, 4))
        self.audio_suelto("PTT-20261209-WA0003.opus", (2026, 12, 9, 7, 30, 10))
        chat = ANDROID + "9/12/26, 7:30 - Mamá: ‎PTT-20261209-WA0003.opus (archivo adjunto)\n"
        (self.celular / "whatsapp" / "Chat de WhatsApp con Mamá.txt").write_text(chat, encoding="utf-8")
        me = mod.Mensajes(self.cfg)
        cambiadas = me.revisar()
        self.assertFalse(any(mod.SIN_CHAT in p.name for p in cambiadas))
        mama = (self.notas / "WhatsApp/Mamá/Mamá 2026-12-09.md").read_text(encoding="utf-8")
        self.assertEqual(mama.count("🎤"), 1)  # solo el "(transcribiendo...)" del mensaje exportado
        self.assertNotIn("Mensaje de voz", mama)
        self.assertEqual(me.pendientes, ["PTT-20261209-WA0003.opus"])

    def test_exportado_sin_archivos_usa_el_audio_copiado(self):
        self.anotar(app="WhatsApp", chat="Mamá", grupo=False, de="Mamá", texto="🎤 Mensaje de voz (0:12)",
                    ts=ms(2026, 12, 9, 7, 30, 4))
        self.audio_suelto("PTT-20261209-WA0003.opus", (2026, 12, 9, 7, 30, 10))
        chat = ANDROID + "9/12/26, 7:30 - Mamá: ‎audio omitido\n"
        (self.celular / "whatsapp" / "Chat de WhatsApp con Mamá.txt").write_text(chat, encoding="utf-8")
        me = mod.Mensajes(self.cfg)
        me.revisar()
        mama = (self.notas / "WhatsApp/Mamá/Mamá 2026-12-09.md").read_text(encoding="utf-8")
        self.assertIn("- **07:30** Mamá: audio omitido\n  > 🎤 *(transcribiendo...)*", mama)
        self.assertNotIn("Mensaje de voz", mama)

    def test_ignora_ocultos_y_otras_carpetas(self):
        (self.celular / "whatsapp" / ".Chat de WhatsApp con X.txt.parcial").write_text(ANDROID, encoding="utf-8")
        (self.celular / "notas.txt").write_text(ANDROID, encoding="utf-8")
        self.assertEqual(mod.Mensajes(self.cfg).fuentes(), ([], []))

    def test_sin_boveda(self):
        self.cfg["obsidian"]["activo"] = False
        me = mod.Mensajes(self.cfg)
        self.assertFalse(me.activo)
        self.assertEqual(me.revisar(), [])


if __name__ == "__main__":
    unittest.main()
