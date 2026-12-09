"""Correos de Gmail al segundo cerebro: una nota de Obsidian por correo (solo lectura).

La primera vez, ``python -m transcriptor gmail`` abre el navegador para autorizar el acceso de
solo lectura (permiso ``gmail.readonly``: no puede enviar, borrar ni cambiar nada). El permiso
queda en ``~/.transcriptor/gmail_token.json``. Luego, con "vigilar" corriendo, cada pocos minutos
se traen los correos nuevos a la carpeta ``Correos`` de la bóveda.

Necesita un cliente OAuth propio ("App de escritorio") de Google Cloud, descargado como
``~/.transcriptor/gmail_cliente.json`` (ver README).
"""
from __future__ import annotations

import base64
import html
import json
import logging
import re
import threading
import time
from datetime import datetime
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser
from pathlib import Path

from . import obsidian

log = logging.getLogger("transcriptor")

PERMISO = "https://www.googleapis.com/auth/gmail.readonly"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
MAX_CUERPO = 20_000   # caracteres del cuerpo por nota (los correos largos se recortan)
SOLAPE = 3600         # segundos que se repiten en cada consulta, por si un correo llegó tarde
MAX_IDS = 20_000      # ids recordados para no repetir correos
ESPERAS = (2, 5, 15, 30, 60)  # segundos entre reintentos cuando Google pide ir más despacio


def carpeta_credenciales() -> Path:
    return Path.home() / ".transcriptor"


# --------------------------------------------------------------------------- leer un correo
def cabecera(msg: dict, nombre: str) -> str:
    for h in msg.get("payload", {}).get("headers", []):
        if h.get("name", "").lower() == nombre.lower():
            return h.get("value", "")
    return ""


def _decodificar(datos: str) -> str:
    crudo = base64.urlsafe_b64decode(datos + "=" * (-len(datos) % 4))
    return crudo.decode("utf-8", errors="replace")


class _Texto(HTMLParser):
    """HTML a texto plano: conserva saltos de línea y quita estilos y scripts."""
    BLOQUES = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.partes: list[str] = []
        self._omitir = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self._omitir += 1
        elif tag in self.BLOQUES:
            self.partes.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self._omitir = max(0, self._omitir - 1)
        elif tag in self.BLOQUES:
            self.partes.append("\n")

    def handle_data(self, data):
        if not self._omitir:
            self.partes.append(data)


def html_a_texto(contenido: str) -> str:
    p = _Texto()
    p.feed(contenido)
    texto = html.unescape("".join(p.partes)).replace("\xa0", " ")
    texto = re.sub(r"[ \t]+", " ", texto)
    return re.sub(r"\n\s*\n+", "\n\n", texto).strip()


def _partes(parte: dict):
    yield parte
    for hija in parte.get("parts", []) or []:
        yield from _partes(hija)


def texto_de(msg: dict) -> str:
    """Cuerpo legible del correo: la parte de texto plano, o la de HTML convertida."""
    plano, enriquecido = [], []
    for parte in _partes(msg.get("payload", {})):
        datos = (parte.get("body") or {}).get("data")
        if not datos or parte.get("filename"):
            continue
        tipo = parte.get("mimeType", "")
        if tipo == "text/plain":
            plano.append(_decodificar(datos))
        elif tipo == "text/html":
            enriquecido.append(html_a_texto(_decodificar(datos)))
    texto = "\n\n".join(plano).strip() or "\n\n".join(enriquecido).strip() or msg.get("snippet", "")
    return re.sub(r"\r\n?", "\n", texto).strip()


def adjuntos_de(msg: dict) -> list[str]:
    return [p["filename"] for p in _partes(msg.get("payload", {})) if p.get("filename")]


def _persona(valor: str) -> str:
    nombre, correo = parseaddr(valor)
    return f"{nombre} <{correo}>" if nombre and correo else (correo or nombre or valor)


def _yaml(texto: str) -> str:
    return json.dumps(texto, ensure_ascii=False)  # una cadena JSON también es YAML válido


def nota_de(msg: dict) -> tuple[str, str, datetime]:
    """Nombre de la nota, su contenido en Markdown y la fecha del correo."""
    fecha = datetime.fromtimestamp(int(msg.get("internalDate", "0")) / 1000)
    asunto = cabecera(msg, "Subject").strip() or "(sin asunto)"
    de = _persona(cabecera(msg, "From"))
    para = [_persona(f"{n} <{c}>" if n else c)
            for n, c in getaddresses([cabecera(msg, "To"), cabecera(msg, "Cc")]) if c]
    cuerpo = texto_de(msg)
    if len(cuerpo) > MAX_CUERPO:
        cuerpo = cuerpo[:MAX_CUERPO].rstrip() + "\n\n[... correo recortado ...]"
    adjuntos = adjuntos_de(msg)
    nombre = obsidian.nombre_valido(f"{fecha:%Y-%m-%d %H%M} {asunto}")[:100].rstrip(" .")
    lineas = [
        "---",
        "tipo: correo",
        obsidian.GENERADO,
        f"fecha: {fecha:%Y-%m-%dT%H:%M}",
        f"de: {_yaml(de)}",
        *obsidian._yaml_lista("para", [p.replace('"', "'") for p in para]),
        f"asunto: {_yaml(asunto)}",
        f"etiquetas_gmail: {_yaml(', '.join(msg.get('labelIds', [])))}",
        f"gmail_id: {msg.get('id', '')}",
        "---",
        f"# {asunto}",
        "",
        f"**De:** {de}  ",
        f"**Fecha:** {obsidian.dia_largo(fecha.date())}, {fecha:%H:%M}  ",
    ]
    if para:
        lineas.append(f"**Para:** {', '.join(para)}  ")
    if adjuntos:
        lineas.append(f"**Adjuntos:** {', '.join(adjuntos)}  ")
    lineas += [f"[Abrir en Gmail](https://mail.google.com/mail/u/0/#all/{msg.get('id', '')})", "", cuerpo, ""]
    return nombre, "\n".join(lineas), fecha


# --------------------------------------------------------------------------- autorización
def sesion(autorizar: bool = False):
    """Sesión HTTP autorizada para la API de Gmail, o None si falta autorizar.
    Con ``autorizar=True`` abre el navegador para dar el permiso (solo la primera vez)."""
    from google.auth.transport.requests import AuthorizedSession, Request
    from google.oauth2.credentials import Credentials

    base = carpeta_credenciales()
    token, cliente = base / "gmail_token.json", base / "gmail_cliente.json"
    cred = None
    if token.exists():
        cred = Credentials.from_authorized_user_file(str(token), [PERMISO])
        if not cred.valid and cred.expired and cred.refresh_token:
            from google.auth.exceptions import RefreshError

            # Sin internet (el PC recién despierta) es TransportError: sube y se reintenta en la
            # próxima vuelta, sin avisar que falta autorizar
            try:
                cred.refresh(Request())
            except RefreshError as e:
                log.warning("Gmail: el permiso caducó o se revocó (%s).", e)
                cred = None
    if not (cred and cred.valid):
        if not autorizar:
            return None
        if not cliente.exists():
            raise FileNotFoundError(f"Falta el cliente OAuth de Google en {cliente} (ver README, sección Gmail).")
        from google_auth_oauthlib.flow import InstalledAppFlow

        flujo = InstalledAppFlow.from_client_secrets_file(str(cliente), [PERMISO])
        cred = flujo.run_local_server(port=0, prompt="consent",
                                      success_message="Listo: ya puedes cerrar esta pestaña y volver al transcriptor.")
    base.mkdir(parents=True, exist_ok=True)
    token.write_text(cred.to_json(), encoding="utf-8")
    return AuthorizedSession(cred)


# --------------------------------------------------------------------------- sincronizar
class Gmail:
    def __init__(self, config: dict, crear_sesion=sesion):
        self.config = config
        self.cfg = config.get("gmail", {})
        self.crear_sesion = crear_sesion
        self.estado_ruta = Path(config["carpeta_salida"]) / ".gmail.json"
        cfg_o = config.get("obsidian", {})
        self.carpeta = (Path(cfg_o["boveda"]).expanduser() / self.cfg.get("carpeta", "Correos")
                        if cfg_o.get("activo") and cfg_o.get("boveda") else None)
        self._hilo: threading.Thread | None = None
        self._ultimo_intento = 0.0
        self.dormir = time.sleep

    @property
    def activo(self) -> bool:
        return bool(self.cfg.get("activo") and self.carpeta)

    def _estado(self) -> dict:
        try:
            return json.loads(self.estado_ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _guardar_estado(self, estado: dict) -> None:
        self.estado_ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.estado_ruta.with_suffix(".tmp")
        tmp.write_text(json.dumps(estado, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.estado_ruta)

    def consulta(self, estado: dict) -> str:
        base = self.cfg.get("consulta", "").strip()
        if estado.get("ultima"):
            desde = f"after:{int(estado['ultima']) - SOLAPE}"
        else:
            desde = f"newer_than:{int(self.cfg.get('dias_iniciales', 30))}d"
        return f"{base} {desde}".strip()

    def _get(self, s, url: str, params: dict):
        """GET con reintentos si Google limita la velocidad (429, o 403 por cuota) o falla un momento (5xx)."""
        for espera in (*ESPERAS, None):
            r = s.get(url, params=params, timeout=60)
            limitado = r.status_code == 429 or r.status_code >= 500 or (
                r.status_code == 403 and "rateLimitExceeded" in getattr(r, "text", ""))
            if not limitado or espera is None:
                return r
            log.info("Gmail pide ir más despacio; espero %d s", espera)
            self.dormir(espera)
        return r

    def _ids(self, s, q: str, maximo: int, vistos: set[str]) -> tuple[list[str], bool]:
        """Ids de correos aún no traídos (del más nuevo al más viejo), hasta `maximo`.
        También dice si quedaron más para la próxima vuelta."""
        ids, pagina = [], None
        while True:
            params = {"q": q, "maxResults": 500}
            if pagina:
                params["pageToken"] = pagina
            r = self._get(s, f"{API}/messages", params)
            r.raise_for_status()
            datos = r.json()
            for m in datos.get("messages", []):
                if m["id"] not in vistos:
                    if len(ids) == maximo:
                        return ids, True
                    ids.append(m["id"])
            pagina = datos.get("nextPageToken")
            if not pagina:
                return ids, False

    def sincronizar(self, s=None) -> list[Path]:
        """Trae los correos nuevos a la bóveda. Devuelve las notas creadas."""
        if not self.carpeta:
            raise RuntimeError("Activa la bóveda de Obsidian (obsidian.activo y obsidian.boveda) para guardar los correos.")
        s = s or self.crear_sesion()
        if s is None:
            raise PermissionError("Gmail no está autorizado. Ejecuta: python -m transcriptor gmail")
        estado = self._estado()
        vistos = set(estado.get("ids", []))
        inicio = time.time()
        q = self.consulta(estado)
        ids, quedan = self._ids(s, q, int(self.cfg.get("max_por_vuelta", 300)), vistos)
        nuevas: list[Path] = []
        completo = False
        try:
            for msg_id in reversed(ids):  # del más viejo al más nuevo
                r = self._get(s, f"{API}/messages/{msg_id}", {"format": "full"})
                if r.status_code == 404:  # lo borraron entre la lista y la lectura
                    vistos.add(msg_id)
                    continue
                r.raise_for_status()
                nombre, contenido, _ = nota_de(r.json())
                ruta = self.carpeta / f"{nombre}.md"
                if ruta.exists() and f"gmail_id: {msg_id}\n" not in ruta.read_text(encoding="utf-8"):
                    ruta = self.carpeta / f"{nombre} ({msg_id[-6:]}).md"  # mismo asunto y minuto
                obsidian._escribir_si_cambia(ruta, contenido)
                nuevas.append(ruta)
                vistos.add(msg_id)
            completo = not quedan
        finally:
            # Lo ya guardado no se repite; la fecha solo avanza si se trajo todo (si no, sigue en la próxima vuelta)
            orden = [i for i in estado.get("ids", []) if i in vistos] + [i for i in reversed(ids) if i in vistos]
            estado["ids"] = list(dict.fromkeys(orden))[-MAX_IDS:]
            if completo:
                estado["ultima"] = inicio
            self._guardar_estado(estado)
        if nuevas:
            log.info("Gmail: %d correo(s) nuevo(s) en %s", len(nuevas), self.carpeta)
        return nuevas

    # --- con "vigilar" ---
    def toca(self, ahora: float | None = None) -> bool:
        ahora = time.time() if ahora is None else ahora
        return self.activo and ahora - self._ultimo_intento >= 60 * float(self.cfg.get("cada_minutos", 15))

    def _vuelta(self, alertas=None) -> None:
        try:
            self.sincronizar()
            if alertas:
                alertas.resolver("gmail", "✅ Los correos vuelven a llegar al segundo cerebro")
        except PermissionError as e:
            log.warning("Gmail: %s", e)
            if alertas:
                alertas.alertar("gmail", "⚠️ Gmail no está autorizado",
                                "Los correos no están llegando. En el PC ejecuta: python -m transcriptor gmail")
        except Exception:
            log.exception("Gmail: no se pudieron traer los correos (se reintenta en la próxima vuelta)")

    def en_segundo_plano(self, alertas=None) -> None:
        """Si toca, trae los correos en otro hilo para no frenar el procesamiento."""
        if (self._hilo and self._hilo.is_alive()) or not self.toca():
            return
        self._ultimo_intento = time.time()
        self._hilo = threading.Thread(target=self._vuelta, args=(alertas,), daemon=True, name="gmail")
        self._hilo.start()
