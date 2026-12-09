"""Uso:
    python -m transcriptor vigilar                      # procesa todo lo que llegue a la carpeta de entrada
    python -m transcriptor procesar audio1.mp3 audio2.m4a
    python -m transcriptor procesar reunion.mp3 --sin-resumen
    python -m transcriptor --modelo small procesar reunion.mp3        # probar rápido
    python -m transcriptor --resumen-local procesar confidencial.mp3  # todo en tu PC (Ollama)
    python -m transcriptor --voces procesar reunion.mp3               # separar y reconocer voces
    python -m transcriptor importar                     # copiar y procesar lo nuevo de la grabadora conectada
    python -m transcriptor importar --unidades          # ver las unidades conectadas y su etiqueta
    python -m transcriptor etiquetar                    # poner nombre a las voces pendientes
    python -m transcriptor obsidian                     # pasar lo ya procesado a la bóveda de Obsidian
    python -m transcriptor preguntar "¿Qué quedé de hacer esta semana?"
    python -m transcriptor semana                       # resumen de esta semana (sin esperar al domingo)
    python -m transcriptor fichas "MAMÁ"                # rehacer ya la ficha de una persona (o un tema)
    python -m transcriptor gmail                        # autorizar Gmail (la primera vez) y traer los correos nuevos
    python -m transcriptor mensajes                     # pasar ya a Obsidian los mensajes de WhatsApp y Teams
    python -m transcriptor voces                        # ver personas guardadas
    python -m transcriptor voces --borrar "Juan"        # borrar la huella de voz de alguien
    python -m transcriptor voces --unir "JUAN" "Juan Pérez"   # misma persona con dos nombres
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from . import config as mod_config


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="transcriptor", description="Transcribe y resume grabaciones de voz.")
    p.add_argument("--config", default="config.yaml", help="ruta al archivo de configuración")
    p.add_argument("--modelo", help="modelo de Whisper (sobrescribe la configuración)")
    p.add_argument("--resumen-local", action="store_true", help="resumir con Ollama: nada sale de tu PC")
    p.add_argument("--voces", action="store_true", help="separar y reconocer voces (aunque no esté en la config)")
    p.add_argument("--registro", type=Path, metavar="ARCHIVO",
                   help="además de la pantalla, escribir el registro en este archivo (rota a los 5 MB)")
    sub = p.add_subparsers(dest="comando", required=True)

    pr = sub.add_parser("procesar", help="procesa uno o varios audios")
    pr.add_argument("archivos", nargs="+", type=Path)
    pr.add_argument("--sin-resumen", action="store_true", help="solo transcribir")

    sub.add_parser("vigilar", help="vigila la carpeta de entrada y la conexión de la grabadora")

    im = sub.add_parser("importar", help="copia los audios nuevos de la grabadora conectada y los procesa")
    im.add_argument("origen", nargs="?", type=Path, help="carpeta de donde copiar (por defecto: detecta la grabadora)")
    im.add_argument("--solo-copiar", action="store_true", help="copiar sin transcribir")
    im.add_argument("--unidades", action="store_true", help="solo mostrar las unidades conectadas y su etiqueta")

    et = sub.add_parser("etiquetar", help="pon nombre a las voces (sin carpetas: todas las pendientes)")
    et.add_argument("carpetas", nargs="*", type=Path)
    et.add_argument("--todos", action="store_true", help="revisar también las reconocidas automáticamente")
    et.add_argument("--sin-resumen", action="store_true", help="no regenerar el resumen con los nombres")

    vo = sub.add_parser("voces", help="lista, une o borra personas de la biblioteca de voces")
    vo.add_argument("--borrar", metavar="NOMBRE")
    vo.add_argument("--unir", nargs=2, metavar=("VIEJO", "NUEVO"),
                    help="une dos nombres de la misma persona y actualiza sus grabaciones")

    pr = sub.add_parser("preguntar", help="pregúntale algo a tu segundo cerebro (las notas de Obsidian)")
    pr.add_argument("pregunta", nargs="+")

    bu = sub.add_parser("buscar", help="lista los momentos de tus grabaciones donde se dijeron unas palabras")
    bu.add_argument("palabras", nargs="+")

    se = sub.add_parser("semana", help="genera ya el resumen de una semana en Obsidian")
    se.add_argument("fecha", nargs="?", help="un día de esa semana, AAAA-MM-DD (por defecto: hoy)")

    fi = sub.add_parser("fichas", help="rehace las fichas de personas y temas en Obsidian")
    fi.add_argument("nombres", nargs="*", help="personas o temas (por defecto: los que tienen grabaciones nuevas)")

    av = sub.add_parser("avisar", help="manda un aviso de prueba al celular (lo muestra la app de Android)")
    av.add_argument("texto", nargs="*", help="texto del aviso")

    rs = sub.add_parser("respaldar", help="hace ya un respaldo cifrado (restic) de todo lo importante")
    rs.add_argument("--lista", action="store_true", help="solo mostrar los respaldos que hay")

    gm = sub.add_parser("gmail", help="autoriza Gmail (solo lectura) y trae los correos nuevos a la bóveda")
    gm.add_argument("--reautorizar", action="store_true", help="volver a dar el permiso (otra cuenta o permiso vencido)")

    me = sub.add_parser("mensajes", help="pasa a la bóveda los mensajes de WhatsApp y Teams que llegaron del celular")
    me.add_argument("--todo", action="store_true", help="rehacer todas las notas aunque no haya nada nuevo")
    me.add_argument("--sin-audios", action="store_true", help="no transcribir las notas de voz pendientes")
    me.add_argument("--sin-fotos", action="store_true", help="no describir las fotos pendientes")

    ob = sub.add_parser("obsidian", help="pasa a la bóveda de Obsidian las grabaciones ya procesadas")
    ob.add_argument("carpetas", nargs="*", type=Path, help="carpetas de salida (por defecto: todas)")
    ob.add_argument("--resumir", action="store_true", help="regenerar el resumen para sacar personas y temas")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    if args.registro:
        from logging.handlers import RotatingFileHandler

        args.registro.parent.mkdir(parents=True, exist_ok=True)
        manejador = RotatingFileHandler(args.registro, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        manejador.setFormatter(logging.Formatter("%(asctime)s  %(levelname)s  %(message)s", "%Y-%m-%d %H:%M:%S"))
        logging.getLogger().addHandler(manejador)

    cfg = mod_config.cargar(args.config)
    if args.modelo:
        cfg["transcripcion"]["modelo"] = args.modelo
    if args.resumen_local:
        cfg["resumen"]["motor"] = "ollama"
    if args.voces:
        cfg["hablantes"]["activo"] = True

    from . import salida as salida_mod
    from .proceso import Procesador

    procesador = Procesador(cfg)

    if args.comando == "procesar":
        errores = 0
        for archivo in args.archivos:
            if not archivo.exists():
                logging.error("No existe: %s", archivo)
                errores += 1
                continue
            try:
                procesador.procesar(archivo, con_resumen=False if args.sin_resumen else None)
            except Exception as e:  # sigue con los demás archivos
                logging.error("Falló %s: %s", archivo.name, e)
                errores += 1
        return 1 if errores else 0

    if args.comando == "importar":
        from . import grabadora

        if args.unidades:
            importador = grabadora.Importador(cfg)
            for raiz, etq, disp in grabadora.unidades():
                marca = "  <-- GRABADORA" if importador.es_grabadora(etq, disp) else ""
                print(f"{raiz}  etiqueta: {etq or '(ninguna)'}  dispositivo: {disp or '?'}{marca}")
            return 0
        importador = grabadora.Importador(cfg, ya_procesado=procesador.ya_procesado)
        if args.origen:
            if not args.origen.is_dir():
                logging.error("No existe la carpeta: %s", args.origen)
                return 1
            origenes, filtrar = [args.origen], False
        else:
            origenes, filtrar = importador.buscar(), True
            if not origenes:
                print("No encontré la grabadora. Conéctala y revisa con: python -m transcriptor importar --unidades")
                return 1
        nuevos = []
        for origen in origenes:
            nuevos += importador.importar(origen, filtrar=filtrar)
        print(f"{len(nuevos)} audio(s) nuevo(s) copiado(s) a {importador.entrada}.")
        if args.solo_copiar:
            return 0
        errores = 0
        for archivo in nuevos:
            if procesador.ya_procesado(archivo):
                continue
            try:
                procesador.procesar(archivo)
            except Exception as e:
                logging.error("Falló %s: %s", archivo.name, e)
                errores += 1
        return 1 if errores else 0

    if args.comando == "etiquetar":
        carpetas = args.carpetas or procesador.carpetas_pendientes()
        if not carpetas:
            print("No hay grabaciones con voces pendientes de etiquetar.")
            return 0
        try:
            for carpeta in carpetas:
                procesador.etiquetar(carpeta, todos=args.todos, con_resumen=False if args.sin_resumen else None)
        except (KeyboardInterrupt, EOFError):
            print("\nEtiquetado interrumpido; lo ya confirmado quedó guardado.")
        return 0

    if args.comando == "obsidian":
        if procesador.boveda() is None:
            print("Activa la bóveda en config.yaml: obsidian.activo: true y obsidian.boveda: \"C:/ruta/a/la/boveda\"")
            return 1
        carpetas = args.carpetas
        if not carpetas and procesador.salida.exists():
            carpetas = [c for c in sorted(procesador.salida.iterdir()) if (c / "transcripcion.json").exists()]
        errores = 0
        for carpeta in carpetas:
            try:
                if args.resumir:
                    t = salida_mod.cargar_transcripcion(carpeta)
                    if t is None:
                        logging.warning("%s: no tiene transcripción.", carpeta.name)
                        continue
                    procesador._resumir(t, carpeta, carpeta.name)
                elif procesador.a_obsidian(carpeta) is None:
                    logging.warning("%s: no tiene resumen; usa --resumir para generarlo.", carpeta.name)
            except Exception as e:
                logging.error("Falló %s: %s", carpeta.name, e)
                errores += 1
        return 1 if errores else 0

    if args.comando == "fichas":
        from .fichas import Fichas

        fichas, temas = Fichas(procesador), Fichas(procesador, "tema")
        if fichas.bov is None:
            print("Activa la bóveda en config.yaml: obsidian.activo: true y obsidian.boveda: ...")
            return 1
        if args.nombres:
            for nombre in args.nombres:
                es_tema = (temas.carpeta / f"{nombre}.md").exists()
                ruta = (temas if es_tema else fichas).generar(nombre)
                print(f"Ficha → {ruta}" if ruta else f"{nombre}: no aparece en ninguna grabación.")
        else:
            hechas = fichas.revisar() + temas.revisar()
            print(f"Fichas actualizadas: {', '.join(hechas) if hechas else 'ninguna (todas al día)'}")
        return 0

    if args.comando == "semana":
        from datetime import date

        from .semanal import Semanal

        sem = Semanal(procesador)
        if sem.bov is None:
            print("Activa la bóveda en config.yaml: obsidian.activo: true y obsidian.boveda: ...")
            return 1
        ruta = sem.generar(date.fromisoformat(args.fecha) if args.fecha else date.today())
        print(f"Resumen semanal → {ruta}" if ruta else "Esa semana no tiene grabaciones.")
        return 0

    if args.comando == "buscar":
        from .buscar import Buscar

        consulta = " ".join(args.palabras)
        lineas, total = Buscar(procesador).buscar(consulta)
        print(f"{total} momento(s) con «{consulta}»" + (f" (los {len(lineas)} más recientes):" if total > len(lineas) else ":"))
        for linea in lineas:
            print(linea.replace("**", ""))
        return 0

    if args.comando == "preguntar":
        from .preguntas import Preguntas

        pr = Preguntas(procesador)
        if pr.bov is None:
            print("Activa la bóveda en config.yaml: obsidian.activo: true y obsidian.boveda: \"C:/ruta/a/la/boveda\"")
            return 1
        print(pr.responder(" ".join(args.pregunta)))
        return 0

    if args.comando == "avisar":
        if procesador.boveda() is None:
            print("Activa la bóveda en config.yaml: obsidian.activo: true y obsidian.boveda: ...")
            return 1
        procesador.avisar("🔔 Prueba", " ".join(args.texto) or "Los avisos del segundo cerebro funcionan.")
        print("Aviso dejado en la bóveda. Llega al celular por Syncthing (la app revisa cada 15 min).")
        return 0

    if args.comando == "respaldar":
        from datetime import datetime

        from .respaldo import Respaldo

        resp = Respaldo(cfg)
        if not resp.cfg.get("repositorio"):
            print("Pon en config.yaml: respaldo.repositorio: \"C:/ruta/al/respaldo\" (y respaldo.activo: true)")
            return 1
        if args.lista:
            for f in resp.fotos():
                print(f"- {datetime.fromisoformat(f['time'][:19]):%Y-%m-%d %H:%M}  {f['short_id']}")
            return 0
        for ruta in resp.rutas():
            print(f"  {ruta}")
        ok = resp.hacer()
        print(f"Respaldo listo en {resp.cfg['repositorio']}" if ok else "El respaldo falló (mira el registro).")
        print(f"Contraseña: {resp.clave}  (guárdala también en otro lugar: sin ella no se puede restaurar)")
        return 0 if ok else 1

    if args.comando == "gmail":
        from . import gmail

        g = gmail.Gmail(cfg)
        if g.carpeta is None:
            print("Activa la bóveda en config.yaml: obsidian.activo: true y obsidian.boveda: ...")
            return 1
        if args.reautorizar:
            (gmail.carpeta_credenciales() / "gmail_token.json").unlink(missing_ok=True)
        try:
            s = gmail.sesion(autorizar=True)
        except FileNotFoundError as e:
            print(e)
            return 1
        nuevas = g.sincronizar(s)
        print(f"{len(nuevas)} correo(s) nuevo(s) en {g.carpeta}")
        if not cfg["gmail"].get("activo"):
            print("Para que lleguen solos con \"vigilar\", pon en config.yaml: gmail.activo: true")
        return 0

    if args.comando == "mensajes":
        from .mensajes import Mensajes

        me = Mensajes(cfg)
        if me.raiz is None:
            print("Activa la bóveda en config.yaml: obsidian.activo: true y obsidian.boveda: ...")
            return 1
        notificaciones, exportados = me.fuentes()
        cambiadas = me.revisar(forzar=args.todo)
        if me.pendientes and not args.sin_audios:
            print(f"Transcribiendo {len(me.pendientes)} nota(s) de voz...")
            me.transcribir_pendientes(procesador.motor)
            cambiadas = list(dict.fromkeys(cambiadas + me.revisar()))
        if me.fotos_pendientes and not args.sin_fotos:
            print(f"Describiendo {len(me.fotos_pendientes)} foto(s) con Claude...")
            me.describir_pendientes()
            cambiadas = list(dict.fromkeys(cambiadas + me.revisar()))
        print(f"{len(notificaciones)} día(s) de notificaciones y {len(exportados)} chat(s) exportado(s) en {me.origen}")
        print(f"{len(cambiadas)} nota(s) actualizada(s) en {me.raiz}")
        return 0

    if args.comando == "voces":
        bib = procesador.biblioteca()
        if args.unir:
            viejo, nuevo = args.unir
            if viejo not in bib.personas and not procesador.carpetas_con_persona(viejo):
                print(f"No hay nadie llamado {viejo!r}.")
                return 1
            carpetas = procesador.unir_personas(viejo, nuevo)
            print(f"{viejo} quedó unido a {nuevo}. Grabaciones actualizadas: {len(carpetas)}.")
            return 0
        if args.borrar:
            if bib.borrar(args.borrar):
                bib.guardar()
                print(f"Se borró la huella de voz de {args.borrar}.")
                return 0
            print(f"No hay nadie llamado {args.borrar!r}.")
            return 1
        if not bib.personas:
            print("La biblioteca de voces está vacía.")
        for nombre in sorted(bib.personas):
            print(f"- {nombre}: {len(bib.personas[nombre])} muestra(s)")
        print(f"\nArchivo: {bib.ruta}")
        return 0

    from .vigilante import vigilar

    return 0 if vigilar(procesador, cfg) else 1


if __name__ == "__main__":
    sys.exit(main())
