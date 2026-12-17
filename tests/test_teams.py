"""Pruebas de los chats de Teams que guarda el flujo de Power Automate."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor import config as mod_config  # noqa: E402
from transcriptor import mensajes as mod_mensajes  # noqa: E402
from transcriptor import teams as mod  # noqa: E402

GRUPO = "19:abc123def456@thread.v2"
UNO = "19:aaa_bbb@unq.gbl.spaces"


def utc(*partes):
    """Hora local → texto UTC como lo da Teams."""
    return datetime(*partes).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.12Z")


def mensaje(chat, de, contenido, cuando, tipo="html", **extra):
    return {"id": "1", "messageType": "message", "createdDateTime": utc(*cuando),
            "from": {"user": {"displayName": de}}, "body": {"contentType": tipo, "content": contenido},
            "conversationId": chat, "attachments": [], **extra}


def ms(*partes):
    return int(datetime(*partes).timestamp() * 1000)


class PruebasTexto(unittest.TestCase):
    def test_quita_html(self):
        cuerpo = {"contentType": "html", "content":
                  "<p>Hola <at id=\"0\">Ana</at>,&nbsp;revisa esto</p><p>Gracias <emoji alt=\"🙏\"></emoji></p>"}
        self.assertEqual(mod.texto_de(cuerpo), "Hola Ana, revisa esto\nGracias 🙏")

    def test_texto_plano(self):
        self.assertEqual(mod.texto_de({"contentType": "text", "content": "a &amp; b"}), "a & b")


class PruebasArchivo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def guardar(self, nombre, d):
        ruta = self.dir / nombre
        ruta.write_text(json.dumps(d), encoding="utf-8")
        return ruta

    def test_lee_mensaje_con_hora_local_y_adjuntos(self):
        d = mensaje(UNO, "Ana Pérez", "<p>Mira el informe</p>", (2026, 12, 9, 9, 24, 47),
                    attachments=[{"name": "Informe.pdf", "contentType": "reference"}])
        chat, m = mod.leer_archivo(self.guardar("a.json", d))
        self.assertEqual(chat, UNO)
        self.assertEqual((m.app, m.de, m.momento.replace(microsecond=0)),
                         ("Teams", "Ana Pérez", datetime(2026, 12, 9, 9, 24, 47)))
        self.assertEqual(m.texto, "Mira el informe\n📎 Informe.pdf")

    def test_ignora_flujo_viejo_eventos_y_borrados(self):
        viejo = {"value": [{"conversationId": UNO, "messageId": "1"}]}
        evento = mensaje(UNO, "", "<systemEventMessage/>", (2026, 12, 9, 9, 0), messageType="systemEventMessage")
        borrado = mensaje(UNO, "Ana", "x", (2026, 12, 9, 9, 0), deletedDateTime="2026-12-09T15:00:00Z")
        llamada = mensaje(UNO, "", "<systemEventMessage/>", (2026, 12, 9, 9, 0), messageType="unknownFutureValue")
        bot = mensaje(GRUPO, "", "<p>Juan Carlos added read.ai meeting notes to the meeting (recording enabled).</p>",
                      (2026, 12, 9, 9, 0))
        for i, d in enumerate((viejo, evento, borrado, llamada, bot)):
            self.assertIsNone(mod.leer_archivo(self.guardar(f"{i}.json", d)))
        (self.dir / "roto.json").write_text("{", encoding="utf-8")
        self.assertIsNone(mod.leer_archivo(self.dir / "roto.json"))


class PruebasNombres(unittest.TestCase):
    def leidos(self, *mensajes):
        res = []
        for chat, de, texto, hora in mensajes:
            res.append((chat, mod_mensajes.Mensaje("Teams", chat, de, texto, hora, exportado=True)))
        return res

    def test_nombre_del_aviso_del_celular_y_de_quienes_escriben(self):
        leidos = self.leidos(
            (GRUPO, "Juan", "buenos días", datetime(2026, 12, 9, 9, 17, 5)),
            (GRUPO, "Moisés", "hola", datetime(2026, 12, 9, 9, 18)),
            (UNO, "Ana", "¿hablamos?", datetime(2026, 12, 9, 10, 0)),
            (UNO, "Moisés", "sí", datetime(2026, 12, 9, 10, 1)),
        )
        avisados = [mod_mensajes.Mensaje("Teams", "Daily Componentes", "Juan", "buenos días",
                                         datetime(2026, 12, 9, 9, 17, 40))]
        nombres = {}
        res = mod.nombrar(leidos, avisados, nombres=nombres)
        self.assertEqual({m.chat for m in res}, {"Daily Componentes", "Ana"})
        self.assertEqual(nombres, {GRUPO: "Daily Componentes"})  # solo se guardan los del aviso

    def test_chat_solo_mio(self):
        res = mod.nombrar(self.leidos((UNO, "Moisés", "nota", datetime(2026, 12, 9, 8, 0))), [], yo="Moisés")
        self.assertEqual(res[0].chat, "Chat aaa_bbb@")


class PruebasBoveda(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        raiz = Path(self.tmp.name)
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = raiz / "entrada"
        self.cfg["carpeta_salida"] = raiz / "salida"
        self.cfg["obsidian"].update(activo=True, boveda=str(raiz / "boveda"))
        self.teams = raiz / "OneDrive - Empresa" / "SegundoCerebro" / "Teams"
        self.teams.mkdir(parents=True)
        self.cfg["mensajes"]["teams_carpeta"] = str(self.teams)
        (raiz / "entrada" / "celular" / "mensajes").mkdir(parents=True)
        self.avisos = raiz / "entrada" / "celular" / "mensajes" / "2026-12-09.jsonl"
        self.notas = raiz / "boveda" / "Mensajes" / "Teams"

    def tearDown(self):
        self.tmp.cleanup()

    def test_nota_del_chat_sin_repetir_el_aviso(self):
        self.avisos.write_text(json.dumps({"app": "Teams", "chat": "Daily Componentes", "grupo": True, "de": "Juan",
                                           "texto": "buenos días", "ts": ms(2026, 12, 9, 9, 17, 30)}) + "\n",
                               encoding="utf-8")
        for i, (de, texto, hora) in enumerate([("Juan", "<p>buenos días</p>", (2026, 12, 9, 9, 17, 5)),
                                               ("Moisés", "<p>hola a todos</p>", (2026, 12, 9, 9, 18))]):
            (self.teams / f"{i}.json").write_text(json.dumps(mensaje(GRUPO, de, texto, hora)), encoding="utf-8")
        cambiadas = mod_mensajes.Mensajes(self.cfg).revisar()
        nota = self.notas / "Daily Componentes" / "Daily Componentes 2026-12-09.md"
        self.assertEqual(cambiadas, [nota])
        texto = nota.read_text(encoding="utf-8")
        self.assertEqual(texto.count("buenos días"), 1)
        self.assertIn("- **09:18** Moisés: hola a todos", texto)
        # Sin cambios no se rehace; con un mensaje nuevo sí
        self.assertEqual(mod_mensajes.Mensajes(self.cfg).revisar(), [])
        (self.teams / "2.json").write_text(json.dumps(mensaje(GRUPO, "Juan", "listo", (2026, 12, 9, 9, 30))),
                                           encoding="utf-8")
        self.assertEqual(mod_mensajes.Mensajes(self.cfg).revisar(), [nota])


if __name__ == "__main__":
    unittest.main()
