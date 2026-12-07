"""Quién habla: separación de voces (pyannote) y reconocimiento con una biblioteca de huellas de voz.

Historia corta:
  1. pyannote escucha el audio y dice "aquí habla la voz A, aquí la voz B" (sin saber quiénes son).
  2. Cada palabra de Whisper se asigna a la voz que sonaba en ese instante.
  3. Cada voz trae una "huella" (embedding). Se compara con las huellas guardadas de las
     personas que ya etiquetaste: si se parece mucho, se pone el nombre solo; si hay duda,
     se sugiere; si no se parece a nadie, queda como HABLANTE_N para que la etiquetes.
"""
from __future__ import annotations

import json
import logging
import os
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .transcribir import Segmento, Transcripcion

log = logging.getLogger("transcriptor")

FRECUENCIA = 16000


@dataclass
class Turno:
    inicio: float
    fin: float
    etiqueta: str


# ---------------------------------------------------------------- separación de voces
class Diarizador:
    """Envuelve el pipeline de pyannote. El modelo se carga al primer uso."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._pipeline = None

    def _cargar(self):
        try:
            import torch
            from pyannote.audio import Pipeline
        except ImportError as e:
            raise RuntimeError(
                "Falta pyannote.audio. Instálalo con: pip install -r requirements-voces.txt"
            ) from e
        token = self.cfg.get("token_huggingface") or os.environ.get("HF_TOKEN")
        modelo = self.cfg["modelo"]
        try:
            pipeline = Pipeline.from_pretrained(modelo, token=token or None)
        except Exception as e:
            raise RuntimeError(
                f"No pude cargar '{modelo}'. Acepta sus condiciones en https://huggingface.co/{modelo} "
                "y pon tu token en hablantes.token_huggingface (o la variable HF_TOKEN)."
            ) from e
        if pipeline is None:
            raise RuntimeError(f"pyannote no devolvió el modelo '{modelo}' (¿token o condiciones sin aceptar?).")
        if self.cfg.get("dispositivo", "cpu") != "cpu":
            pipeline.to(torch.device(self.cfg["dispositivo"]))
        return pipeline

    def diarizar(self, audio: np.ndarray) -> tuple[list[Turno], dict[str, list[float]]]:
        import torch

        if self._pipeline is None:
            self._pipeline = self._cargar()
        opciones = {k: self.cfg[k] for k in ("num_speakers", "min_speakers", "max_speakers") if self.cfg.get(k)}
        # Le pasamos el audio ya decodificado: evita depender de ffmpeg/torchcodec en Windows
        entrada = {"waveform": torch.from_numpy(audio).unsqueeze(0), "sample_rate": FRECUENCIA}
        salida = self._pipeline(entrada, **opciones)

        # pyannote 4: DiarizeOutput (con huellas). Modelos antiguos: solo Annotation.
        anotacion = getattr(salida, "exclusive_speaker_diarization", salida)
        completa = getattr(salida, "speaker_diarization", salida)
        turnos = [Turno(seg.start, seg.end, etq) for seg, _, etq in anotacion.itertracks(yield_label=True)]
        huellas = {}
        emb = getattr(salida, "speaker_embeddings", None)
        if emb is not None:
            for etq, vec in zip(completa.labels(), emb):
                if np.linalg.norm(vec) > 1e-6:  # pyannote rellena con ceros si no pudo calcularla
                    huellas[etq] = [float(x) for x in vec]
        return turnos, huellas


# ---------------------------------------------------------------- asignar voces al texto
def _quien(inicio: float, fin: float, turnos: list[Turno]) -> str | None:
    mejor, solape_max = None, 0.0
    for t in turnos:
        solape = min(fin, t.fin) - max(inicio, t.inicio)
        if solape > solape_max:
            mejor, solape_max = t.etiqueta, solape
    if mejor is None and turnos:  # palabra en un hueco: el turno más cercano
        centro = (inicio + fin) / 2
        mejor = min(turnos, key=lambda t: min(abs(centro - t.inicio), abs(centro - t.fin))).etiqueta
    return mejor


def asignar(t: Transcripcion, turnos: list[Turno]) -> dict[str, str]:
    """Asigna hablante a cada segmento, partiéndolo por palabras si cambia de voz a mitad de frase.

    Devuelve el mapeo etiqueta de pyannote -> etiqueta legible (HABLANTE_1, 2... por orden de aparición).
    """
    nuevos: list[Segmento] = []
    for s in t.segmentos:
        if not s.palabras:
            nuevos.append(Segmento(s.inicio, s.fin, s.texto, _quien(s.inicio, s.fin, turnos)))
            continue
        tramo, actual = [], None
        for p in s.palabras:
            quien = _quien(p[0], p[1], turnos)
            if tramo and quien != actual:
                nuevos.append(_segmento_de(tramo, actual))
                tramo = []
            tramo.append(p)
            actual = quien
        if tramo:
            nuevos.append(_segmento_de(tramo, actual))

    renombre: dict[str, str] = {}
    for s in nuevos:
        if s.hablante and s.hablante not in renombre:
            renombre[s.hablante] = f"HABLANTE_{len(renombre) + 1}"
        s.hablante = renombre.get(s.hablante) if s.hablante else None
    t.segmentos = [s for s in nuevos if s.texto]
    return renombre


def _segmento_de(palabras: list, hablante: str | None) -> Segmento:
    texto = "".join(p[2] for p in palabras).strip()
    return Segmento(palabras[0][0], palabras[-1][1], texto, hablante, palabras)


# ---------------------------------------------------------------- biblioteca de voces
def _coseno(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


class BibliotecaVoces:
    """Huellas de voz de las personas que ya etiquetaste. Se guarda SOLO en tu PC (JSON).

    Cada muestra recuerda de qué grabación salió ("origen"), así una corrección
    posterior quita la muestra de la persona equivocada.
    """

    def __init__(self, ruta: Path, max_muestras: int = 20):
        self.ruta = Path(ruta)
        self.max_muestras = max_muestras
        self.personas: dict[str, list[dict]] = {}
        if self.ruta.exists():
            self.personas = json.loads(self.ruta.read_text(encoding="utf-8")).get("personas", {})

    def guardar(self) -> None:
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self.ruta.write_text(json.dumps({"version": 1, "personas": self.personas}), encoding="utf-8")

    def quitar_origen(self, origen: str) -> None:
        for nombre in list(self.personas):
            self.personas[nombre] = [m for m in self.personas[nombre] if m["origen"] != origen]
            if not self.personas[nombre]:
                del self.personas[nombre]

    def agregar(self, nombre: str, huella: list[float], origen: str) -> None:
        self.quitar_origen(origen)
        muestras = self.personas.setdefault(nombre, [])
        muestras.append({"huella": huella, "origen": origen})
        del muestras[: -self.max_muestras]  # conserva las más recientes

    def borrar(self, nombre: str) -> bool:
        return self.personas.pop(nombre, None) is not None

    def similitud(self, huella: list[float], nombre: str) -> float:
        v = np.asarray(huella)
        return max(_coseno(v, np.asarray(m["huella"])) for m in self.personas[nombre])

    def identificar(self, huellas: dict[str, list[float]], umbral_auto: float, umbral_sugerencia: float) -> dict:
        """Para cada voz devuelve {nombre, similitud, estado}. Una persona no se asigna a dos voces."""
        pares = sorted(
            ((self.similitud(h, n), etq, n) for etq, h in huellas.items() for n in self.personas),
            reverse=True,
        )
        resultado = {etq: {"nombre": None, "similitud": None, "estado": "desconocido"} for etq in huellas}
        usados_etq, usados_nombre = set(), set()
        for sim, etq, nombre in pares:
            if sim < umbral_sugerencia:
                break
            if etq in usados_etq or nombre in usados_nombre:
                continue
            usados_etq.add(etq)
            usados_nombre.add(nombre)
            estado = "automatico" if sim >= umbral_auto else "sugerido"
            resultado[etq] = {"nombre": nombre, "similitud": round(sim, 3), "estado": estado}
        return resultado


# ---------------------------------------------------------------- muestras para escuchar
def guardar_muestras(audio: np.ndarray, t: Transcripcion, carpeta: Path, max_segundos: float = 15.0) -> None:
    """Guarda muestras/HABLANTE_N.wav con las intervenciones más largas de cada voz, para reconocerla al oído."""
    carpeta.mkdir(parents=True, exist_ok=True)
    por_hablante: dict[str, list[Segmento]] = {}
    for s in t.segmentos:
        if s.hablante:
            por_hablante.setdefault(s.hablante, []).append(s)
    silencio = np.zeros(int(0.6 * FRECUENCIA), dtype=np.float32)
    for etq, segs in por_hablante.items():
        trozos, total = [], 0.0
        for s in sorted(segs, key=lambda s: s.fin - s.inicio, reverse=True):
            dur = min(s.fin - s.inicio, max_segundos - total)
            if dur < 1.0:
                break
            a = int(s.inicio * FRECUENCIA)
            trozos += [audio[a : a + int(dur * FRECUENCIA)], silencio]
            total += dur
        if not trozos:
            continue
        datos = np.clip(np.concatenate(trozos), -1, 1)
        with wave.open(str(carpeta / f"{etq}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(FRECUENCIA)
            w.writeframes((datos * 32767).astype("<i2").tobytes())


def cargar_audio(ruta: Path) -> np.ndarray:
    from faster_whisper import decode_audio  # usa PyAV: no necesita ffmpeg instalado

    return decode_audio(str(ruta), sampling_rate=FRECUENCIA)


# ---------------------------------------------------------------- archivo hablantes.json de cada grabación
def ruta_info(carpeta: Path) -> Path:
    return carpeta / "hablantes.json"


def leer_info(carpeta: Path) -> dict | None:
    r = ruta_info(carpeta)
    return json.loads(r.read_text(encoding="utf-8")) if r.exists() else None


def escribir_info(carpeta: Path, info: dict) -> None:
    ruta_info(carpeta).write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")


def _con_nombre(h: dict) -> bool:
    return bool(h.get("nombre")) and (h.get("confirmado") or h.get("estado") == "automatico")


def nombres_a_mostrar(info: dict) -> dict[str, str]:
    """Solo los nombres reconocidos con confianza o confirmados se muestran; el resto sigue como HABLANTE_N."""
    return {etq: h["nombre"] for etq, h in info["hablantes"].items() if _con_nombre(h)}


def pendientes(info: dict) -> list[str]:
    """Voces que necesitan que les pongas nombre (las reconocidas automáticamente no)."""
    return [etq for etq, h in info["hablantes"].items() if not _con_nombre(h) and not h.get("omitido")]
