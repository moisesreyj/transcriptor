"""Pruebas del servidor MCP del segundo cerebro (sin red)."""
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcriptor import config as mod_config  # noqa: E402
from transcriptor.mcp_servidor import SegundoCerebro  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
