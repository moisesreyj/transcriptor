"""Pruebas del servidor MCP del segundo cerebro (sin red)."""
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor import config as mod_config, obsidian, salida, trabajo  # noqa: E402
from transcriptor.mcp_servidor import SegundoCerebro, crear_app, leer_clave  # noqa: E402
from transcriptor.transcribir import Segmento, Transcripcion  # noqa: E402


class PruebasSegundoCerebro(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.raiz / "entrada"
        self.cfg["carpeta_salida"] = self.raiz / "salida"
        self.cfg["obsidian"].update(activo=True, boveda=str(self.raiz / "boveda"))
        (self.raiz / "boveda" / "Grabaciones").mkdir(parents=True)
        # Se crea una nota de ejemplo en la bóveda
        nota = self.raiz / "boveda" / "Grabaciones" / "2026-12-10 0900 Reunión con Ana.md"
        nota.write_text("""---
tipo: grabación
fecha: 2026-12-10T09:00
---

# Reunión con Ana

## Tareas y pendientes
- [ ] Enviar el informe (Ana) 📅 2026-12-12
- [x] Reservar la sala (Ana)
- [ ] Llamar al técnico

## Mis notas
""", encoding="utf-8")
        # Se crea Pendientes.md vacío
        (self.raiz / "boveda" / "Pendientes.md").write_text("""---
tipo: índice
---

# Pendientes

## Mis notas
""", encoding="utf-8")
        self.cerebro = SegundoCerebro(self.cfg)

    def tearDown(self):
        shutil.rmtree(self.raiz, ignore_errors=True)

    def agregar(self, nombre, *tareas):
        """Otra grabación con esas tareas abiertas."""
        ruta = self.raiz / "boveda" / "Grabaciones" / f"{nombre}.md"
        ruta.write_text(f"---\ntipo: grabación\nfecha: {nombre[:10]}T{nombre[11:13]}:{nombre[13:15]}\n---\n\n"
                        f"# {nombre[16:]}\n\n## Tareas y pendientes\n"
                        + "".join(f"- [ ] {t}\n" for t in tareas) + "\n## Mis notas\n", encoding="utf-8")
        return ruta

    def test_pendientes_todas_omite_hechas(self):
        # En la nota solo está "Enviar el informe" y "Llamar al técnico" pendientes
        r = self.cerebro.pendientes(cuando="todas")
        self.assertEqual(r["total"], 2)
        tareas = [t["tarea"] for t in r["tareas"]]
        self.assertNotIn("Reservar la sala (Ana)", tareas)

    def test_vencidas_hoy_semana_con_fecha_sin_fecha(self):
        self.agregar("2026-12-01 1000 Plazos", "Ayer 📅 2026-12-10", "Hoy 📅 2026-12-11",
                     "Séptimo día 📅 2026-12-18", "Octavo día 📅 2026-12-19")
        esperado = {
            "vencidas": ["Ayer"],
            "hoy": ["Hoy"],
            "semana": ["Hoy", "Enviar el informe (Ana)", "Séptimo día"],
            "con_fecha": ["Ayer", "Hoy", "Enviar el informe (Ana)", "Séptimo día", "Octavo día"],
            "sin_fecha": ["Llamar al técnico"],
        }
        for cuando, tareas in esperado.items():
            with self.subTest(cuando):
                r = self.cerebro.pendientes(cuando, hoy=date(2026, 12, 11))
                self.assertEqual([t["tarea"].split(" 📅")[0] for t in r["tareas"]], tareas)
                self.assertEqual(r["total"], len(tareas))
                self.assertTrue(all(t["vencida"] == (t["para"] == "2026-12-10") for t in r["tareas"]))

    def test_orden(self):
        self.agregar("2026-12-01 1000 Vieja", "Lejana 📅 2026-12-30", "Sin fecha vieja", "Cercana 📅 2026-12-11")
        r = self.cerebro.pendientes()
        self.assertEqual([t["tarea"].split(" 📅")[0] for t in r["tareas"]],
                         ["Cercana", "Enviar el informe (Ana)", "Lejana", "Llamar al técnico", "Sin fecha vieja"])

    def test_filtro_sin_tildes(self):
        self.agregar("2026-12-01 1000 Compras", "Comprar pan")
        def tareas(filtro):
            return [t["tarea"].split(" 📅")[0] for t in self.cerebro.pendientes(filtro=filtro)["tareas"]]
        self.assertEqual(tareas("TECNICO"), ["Llamar al técnico"])  # en la tarea
        self.assertEqual(tareas("reunion"), ["Enviar el informe (Ana)", "Llamar al técnico"])  # en el título
        self.assertEqual(tareas("ana informe"), ["Enviar el informe (Ana)"])  # todas las palabras

    def test_cuando_invalido(self):
        with self.assertRaises(ValueError):
            self.cerebro.pendientes(cuando="invalido")

    def test_marca_hecha_en_pendientes(self):
        pend = self.raiz / "boveda" / "Pendientes.md"
        pend.write_text("""---
tipo: índice
---

# Pendientes

## Mis notas
""", encoding="utf-8")
        nota = self.raiz / "boveda" / "Grabaciones" / "2026-12-10 0900 Reunión con Ana.md"
        # Marcar "Llamar al técnico" como hecha en Pendientes usando el nombre de la nota
        pend.write_text("""---
tipo: índice
---

# Pendientes

### [[2026-12-10 0900 Reunión con Ana|texto]]
- [x] Llamar al técnico

## Mis notas
""", encoding="utf-8")
        r = self.cerebro.pendientes(cuando="todas")
        tareas = [t["tarea"] for t in r["tareas"]]
        self.assertNotIn("Llamar al técnico", tareas)
        self.assertEqual(r["total"], 1)
        self.assertEqual(r["tareas"][0]["tarea"], "Enviar el informe (Ana) 📅 2026-12-12")

    def test_tareas_a_mano_en_mis_notas(self):
        pend = self.raiz / "boveda" / "Pendientes.md"
        pend.write_text("""---
tipo: índice
---

# Pendientes

## Mis notas
- [ ] Tarea manual y
- [x] Tarea manual hecha
""", encoding="utf-8")
        r = self.cerebro.pendientes(cuando="todas")
        tareas = [t["tarea"] for t in r["tareas"]]
        self.assertIn("Tarea manual y", tareas)
        self.assertNotIn("Tarea manual hecha", tareas)

    def test_leer_nota_exacta(self):
        r = self.cerebro.leer_nota("2026-12-10 0900 Reunión con Ana")
        self.assertIn("# Reunión con Ana", r)

    def test_leer_nota_parcial(self):
        r = self.cerebro.leer_nota("reunión con Ana")
        self.assertIn("# Reunión con Ana", r)

    def test_leer_nota_ambigua(self):
        # Crear dos notas parecidas
        nota2 = self.raiz / "boveda" / "Grabaciones" / "2026-12-10 1000 Reunión con Ana segunda.md"
        nota2.write_text("""---
tipo: grabación
fecha: 2026-12-10T10:00
---

# Reunión con Ana segunda

## Tareas y pendientes
- [ ] Tarea

## Mis notas
""", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.cerebro.leer_nota("Reunión con Ana")

    def test_leer_nota_inexistente(self):
        with self.assertRaises(ValueError):
            self.cerebro.leer_nota("Nota que no existe")

    def test_no_lee_fuera_de_la_boveda(self):
        (self.raiz / "secreto.md").write_text("datos secretos", encoding="utf-8")
        for nombre in ("../secreto", "../../secreto.md", "secreto", str(self.raiz / "secreto.md")):
            with self.subTest(nombre), self.assertRaises(ValueError):
                self.cerebro.leer_nota(nombre)

    def test_no_lee_correos_ni_mensajes(self):
        for carpeta in ("Correos", "Mensajes"):
            (self.raiz / "boveda" / carpeta).mkdir()
            (self.raiz / "boveda" / carpeta / "privado.md").write_text("privado", encoding="utf-8")
            for nombre in ("privado", f"{carpeta}/privado"):
                with self.subTest(nombre), self.assertRaises(ValueError):
                    self.cerebro.leer_nota(nombre)

    def test_marcar_hecha(self):
        nota = self.raiz / "boveda" / "Grabaciones" / "2026-12-10 0900 Reunión con Ana.md"
        antes = nota.read_text(encoding="utf-8")
        self.cerebro.marcar_hecha("Llamar al técnico", "2026-12-10 0900 Reunión con Ana")
        self.assertEqual(nota.read_text(encoding="utf-8"),
                         antes.replace("- [ ] Llamar al técnico", "- [x] Llamar al técnico"))
        self.assertEqual(self.cerebro.pendientes()["total"], 1)

    def test_marcar_hecha_dos_veces(self):
        self.cerebro.marcar_hecha("Llamar al técnico", "2026-12-10 0900 Reunión con Ana")
        r = self.cerebro.marcar_hecha("Llamar al técnico", "2026-12-10 0900 Reunión con Ana")
        self.assertTrue(r["hecha"])
        self.assertIn("aviso", r)
        self.assertTrue("ya estaba" in r["aviso"].lower())

    def test_marcar_hecha_tarea_inexistente(self):
        nota = self.raiz / "boveda" / "Grabaciones" / "2026-12-10 0900 Reunión con Ana.md"
        antes = nota.read_text(encoding="utf-8")
        with self.assertRaises(ValueError):
            self.cerebro.marcar_hecha("Tarea que no está", "2026-12-10 0900 Reunión con Ana")
        despues = nota.read_text(encoding="utf-8")
        self.assertEqual(antes, despues)

    def test_sin_boveda(self):
        cfg = self.cfg.copy()
        cfg["obsidian"]["activo"] = False
        with self.assertRaises(ValueError):
            SegundoCerebro(cfg)

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "falta el paquete mcp (requirements-mcp.txt)")
    def test_por_el_protocolo(self):
        """Como lo usa Claude: arranca el proceso, lista las herramientas y llama a una."""
        import asyncio

        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        archivo = self.raiz / "config.yaml"
        archivo.write_text(json.dumps({
            "carpeta_entrada": str(self.raiz / "entrada"), "carpeta_salida": str(self.raiz / "salida"),
            "obsidian": {"activo": True, "boveda": str(self.raiz / "boveda")}}), encoding="utf-8")
        lanzador = Path(__file__).resolve().parents[1] / "scripts" / "servidor_mcp.py"

        async def probar():
            orden = StdioServerParameters(command=sys.executable, args=[str(lanzador), "--config", str(archivo)],
                                          cwd=str(self.raiz))
            async with stdio_client(orden) as (lee, escribe), ClientSession(lee, escribe) as s:
                await s.initialize()
                nombres = {t.name for t in (await s.list_tools()).tools}
                r = await s.call_tool("pendientes", {"filtro": "tecnico"})
                return nombres, r

        nombres, r = asyncio.run(asyncio.wait_for(probar(), 40))
        self.assertEqual(nombres, {"pendientes", "buscar", "leer_nota", "marcar_hecha"})
        self.assertFalse(r.isError)
        self.assertIn("Llamar al técnico", r.content[0].text)


CLAVE = "k" * 40


class PruebasDesdeOtroPC(unittest.TestCase):
    """Con --red solo se ven las grabaciones de trabajo, y solo con la clave."""

    def setUp(self):
        self.raiz = Path(tempfile.mkdtemp())
        self.cfg = mod_config.cargar(None)
        self.cfg["carpeta_entrada"] = self.raiz / "entrada"
        self.cfg["carpeta_salida"] = self.raiz / "salida"
        self.cfg["obsidian"].update(activo=True, boveda=str(self.raiz / "boveda"))
        self.cfg["mcp_red"]["notas_excluidas"] = ["2026-12-05 0900 Excluida"]
        self.nota("2026-12-01 0900 Trabajo", "Desarrollo de software", "Organización personal")
        self.nota("2026-12-02 0900 Mezclada", "Desarrollo de software", "Vida familiar")
        self.nota("2026-12-03 0900 Casa", "Organización personal")
        self.nota("2026-12-04 0900 Sin temas")
        self.nota("2026-12-05 0900 Excluida", "Desarrollo de software")
        self.nota("2026-12-06 0900 Tema nuevo", "Pruebas de software", "Finanzas")
        boveda = self.raiz / "boveda"
        (boveda / "Pendientes.md").write_text(
            "---\ntipo: índice\n---\n# Pendientes\n\n## Mis notas\n- [ ] Tarea a mano\n", encoding="utf-8")
        for carpeta in ("Diario", "Semanas", "Personas", "Temas", "Correos", "Mensajes"):
            (boveda / carpeta).mkdir()
            (boveda / carpeta / f"Ficha {carpeta}.md").write_text("privado", encoding="utf-8")
        self.cerebro = SegundoCerebro(self.cfg, self.cfg["mcp_red"])

    def tearDown(self):
        shutil.rmtree(self.raiz, ignore_errors=True)

    def nota(self, nombre, *temas):
        """Nota con una tarea, y su grabación, donde se dice "presupuesto"."""
        carpeta = self.raiz / "boveda" / "Grabaciones"
        carpeta.mkdir(parents=True, exist_ok=True)
        lista = "temas:\n" + "".join(f'  - "[[{t}]]"\n' for t in temas) if temas else ""
        ruta = carpeta / f"{nombre}.md"
        ruta.write_text(f"---\ntipo: grabación\nfecha: {nombre[:10]}T09:00\n{lista}---\n\n# {nombre[16:]}\n\n"
                        f"## Tareas y pendientes\n- [ ] Hacer {nombre[16:]}\n\n## Mis notas\n", encoding="utf-8")
        grabacion = self.raiz / "salida" / f"{nombre[:10]}_0900_x"
        salida.guardar_transcripcion(Transcripcion([Segmento(0, 2, f"presupuesto de {nombre[16:]}")], "es", 2),
                                     grabacion)
        (grabacion / "obsidian.json").write_text(json.dumps({"nota": str(ruta)}), encoding="utf-8")

    def test_pendientes_solo_de_trabajo(self):
        self.assertEqual([t["tarea"] for t in self.cerebro.pendientes()["tareas"]], ["Hacer Trabajo"])

    def test_buscar_solo_en_trabajo(self):
        r = self.cerebro.buscar("presupuesto")
        self.assertEqual(r["total"], 1)
        self.assertIn("Trabajo", r["resultados"][0])
        self.assertEqual(SegundoCerebro(self.cfg).buscar("presupuesto")["total"], 6)  # en este PC, todas

    def test_no_lee_ni_nombra_lo_demas(self):
        self.assertIn("# Trabajo", self.cerebro.leer_nota("Trabajo"))
        self.assertIn("# Trabajo", self.cerebro.leer_nota("2026-12"))  # parecido a todas: solo cuenta la visible
        for nombre in ("Mezclada", "Casa", "Sin temas", "Excluida", "Tema nuevo", "Pendientes", "Ficha"):
            with self.subTest(nombre), self.assertRaises(ValueError) as e:
                self.cerebro.leer_nota(nombre)
            self.assertIn("No hay ninguna nota", str(e.exception))

    def test_no_marca_lo_demas(self):
        ruta = self.raiz / "boveda" / "Grabaciones" / "2026-12-03 0900 Casa.md"
        antes = ruta.read_bytes()
        with self.assertRaises(ValueError):
            self.cerebro.marcar_hecha("Hacer Casa", ruta.stem)
        self.assertEqual(ruta.read_bytes(), antes)

    def test_sin_temas_no_arranca(self):
        with self.assertRaises(ValueError):
            SegundoCerebro(self.cfg, {"temas": []})
        with self.assertRaises(ValueError):
            crear_app(SegundoCerebro(self.cfg), CLAVE)

    def test_clave(self):
        archivo = self.raiz / "claves" / "red.clave"
        clave = leer_clave({"clave_archivo": str(archivo)})
        self.assertGreaterEqual(len(clave), 32)
        self.assertEqual(leer_clave({"clave_archivo": str(archivo)}), clave)
        archivo.write_text("", encoding="utf-8")
        with self.assertRaises(ValueError):
            leer_clave({"clave_archivo": str(archivo)})

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "falta el paquete mcp (requirements-mcp.txt)")
    def test_por_http(self):
        """Como lo usa el otro PC: sin clave no entra; con ella solo ve lo de trabajo."""
        import asyncio
        import socket

        import httpx
        import uvicorn
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            puerto = s.getsockname()[1]
        url = f"http://127.0.0.1:{puerto}/mcp"

        async def probar():
            servidor = uvicorn.Server(uvicorn.Config(crear_app(self.cerebro, CLAVE), host="127.0.0.1", port=puerto,
                                                     log_config=None))
            tarea = asyncio.create_task(servidor.serve())
            while not servidor.started:
                await asyncio.sleep(0.05)
            try:
                async with httpx.AsyncClient() as c:
                    codigos = [(await c.post(url, json={}, headers=h)).status_code for h in (
                        {}, {"Authorization": "Bearer otra"}, {"Authorization": CLAVE})]
                cabeceras = {"Authorization": f"Bearer {CLAVE}", "Host": "pc.ejemplo.ts.net:8765"}
                async with streamablehttp_client(url, headers=cabeceras) as (lee, escribe, _), \
                        ClientSession(lee, escribe) as s:
                    await s.initialize()
                    self.assertIn("guardar_trabajo", {t.name for t in (await s.list_tools()).tools})
                    return codigos, await s.call_tool("pendientes", {})
            finally:
                servidor.should_exit = True
                await tarea

        codigos, r = asyncio.run(asyncio.wait_for(probar(), 40))
        self.assertEqual(codigos, [401, 401, 401])
        self.assertFalse(r.isError)
        self.assertIn("Hacer Trabajo", r.content[0].text)
        self.assertNotIn("Casa", r.content[0].text)

    # --- guardar notas ---
    def foto(self):
        """Contenido de toda la bóveda fuera de la carpeta Trabajo."""
        boveda = self.raiz / "boveda"
        return {r: r.read_bytes() for r in boveda.rglob("*.md") if r.parent.name != "Trabajo"}

    def enviar(self, tipo, contenido, fecha="", ahora=datetime(2026, 12, 10, 17, 30)):
        return trabajo.guardar(self.cerebro.bov, tipo, contenido, fecha, ["Desarrollo de software"], ahora)

    def test_guarda_solo_en_trabajo(self):
        antes = self.foto()
        r = self.cerebro.guardar_trabajo("bitacora", "---\ntipo: x\n---\n# Otro título\n\n## Resumen\nAvancé.")
        self.enviar("estado", "## Resumen\nBien.")
        self.enviar("informe", "## Resumen\nMes.")
        self.assertEqual(self.foto(), antes)
        nombres = {r.name for r in (self.raiz / "boveda" / "Trabajo").iterdir()}
        self.assertEqual(nombres, {f"{date.today()} Bitácora de trabajo.md", "Estado del trabajo.md",
                                   "2026-12 Informe de trabajo.md"})
        nota = self.cerebro.leer_nota(r["guardada"])  # y se puede leer desde el otro PC
        self.assertIn("Avancé.", nota)
        self.assertNotIn("Otro título", nota)

    def test_rechaza_tipo_fecha_y_tamano(self):
        for tipo, contenido, fecha in (("../Pendientes", "x", ""), ("nota", "x", ""), ("bitacora", "", ""),
                                       ("bitacora", "x", "../../x"), ("bitacora", "x", "2026-12-11"),
                                       ("bitacora", "x", "2026-10-01"), ("bitacora", "x" * 30_001, ""),
                                       ("bitacora", "## Mis notas\nx", "")):
            with self.subTest(tipo=tipo, fecha=fecha), self.assertRaises(ValueError):
                self.enviar(tipo, contenido, fecha)
        self.assertFalse((self.raiz / "boveda" / "Trabajo").exists())

    def test_rechaza_secretos_sin_repetirlos(self):
        secretos = ["password=Abc12345xyz", "Contraseña: `S3guro2026`", "AccountKey=abcd1234EFGH==",
                    "Server=x;User=sa;Pwd=Clave2026;", "https://ana:clave9@servidor/x", "ghp_" + "a1" * 18,
                    "-----BEGIN RSA PRIVATE KEY-----", "Authorization: Bearer abcdefghij0123456789xyz"]
        for s in secretos:
            with self.subTest(s), self.assertRaises(ValueError) as e:
                self.enviar("estado", f"## Resumen\nBien\n{s}")
            self.assertIn("línea 3", str(e.exception))
            self.assertNotIn(s, str(e.exception))
        for normal in ("La OPE manda el token a HandlePDF", "Falta la contraseña: pedirla a Edwin",
                       "Clave: terminar el PR 659", "Ver https://dev.azure.com/org/repo"):
            with self.subTest(normal):
                self.enviar("estado", f"## Resumen\n{normal}")

    def test_estado_conserva_hechas_y_mis_notas(self):
        cuerpo = "## Resumen\nBien.\n\n## Tareas y pendientes\n- [ ] Revisar PR\n- [ ] Subir cambios\n- [ ] Llamar"
        self.assertEqual(self.enviar("estado", cuerpo)["tareas_abiertas"], 3)
        ruta = self.raiz / "boveda" / "Trabajo" / "Estado del trabajo.md"
        ruta.write_text(ruta.read_text(encoding="utf-8").replace("[ ] Revisar", "[x] Revisar") + "\nIdea mía\n",
                        encoding="utf-8")
        (self.raiz / "boveda" / "Pendientes.md").write_text(  # recién marcada en el celular
            "# Pendientes\n\n### [[Estado del trabajo|x]]\n- [x] Subir cambios\n", encoding="utf-8")
        r = self.enviar("estado", cuerpo, ahora=datetime(2026, 12, 11, 17, 30))
        self.assertEqual((r["reemplazo"], r["tareas_abiertas"]), (True, 1))
        self.assertIn("Idea mía", ruta.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):  # un envío atrasado no pisa el estado más nuevo
            self.enviar("estado", cuerpo, "2026-12-09")

    def test_aparece_en_pendientes_y_diario(self):
        self.enviar("estado", "## Resumen\nEstado secreto.\n\n## Tareas y pendientes\n- [ ] Revisar PR")
        self.enviar("bitacora", "## Resumen\nHoy avancé.\n### [[2026-12-03 0900 Casa]]\n- [x] [x] Hacer Casa\n\n"
                                "## Tareas y pendientes\n- [ ] Repetida")
        self.cerebro.bov.actualizar_indices(date(2026, 12, 10))
        self.cerebro.bov.actualizar_indices(date(2026, 12, 10))
        boveda = self.raiz / "boveda"
        pendientes = (boveda / "Pendientes.md").read_text(encoding="utf-8")
        self.assertIn("- [ ] Revisar PR", pendientes)
        self.assertNotIn("Repetida", pendientes)
        diario = (boveda / "Diario" / "2026-12-10.md").read_text(encoding="utf-8")
        self.assertIn("## Trabajo", diario)
        self.assertIn("Hoy avancé.", diario)
        self.assertNotIn("Estado secreto", diario)
        casa = (boveda / "Grabaciones" / "2026-12-03 0900 Casa.md").read_text(encoding="utf-8")
        self.assertIn("- [ ] Hacer Casa", casa)  # una bitácora no puede marcar tareas de otras notas
        self.assertEqual(obsidian.tareas_de(casa), [(False, "Hacer Casa")])

    def test_guardar_desactivado_o_en_local(self):
        for cerebro in (SegundoCerebro(self.cfg), SegundoCerebro(self.cfg, {**self.cfg["mcp_red"], "guardar": False})):
            with self.assertRaises(ValueError):
                cerebro.guardar_trabajo("estado", "x")


if __name__ == "__main__":
    unittest.main()
