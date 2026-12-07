"""Motores de transcripción: faster-whisper (por defecto) y whisper.cpp."""
from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Segmento:
    inicio: float  # segundos
    fin: float
    texto: str
    hablante: str | None = None  # etiqueta interna, p. ej. "HABLANTE_1"
    palabras: list | None = None  # [[inicio, fin, palabra], ...] para separar por hablante


@dataclass
class Transcripcion:
    segmentos: list[Segmento] = field(default_factory=list)
    idioma: str | None = None
    duracion: float = 0.0
    hablantes: dict[str, str] = field(default_factory=dict)  # etiqueta -> nombre a mostrar

    @property
    def texto(self) -> str:
        return " ".join(s.texto.strip() for s in self.segmentos).strip()

    @property
    def tiene_hablantes(self) -> bool:
        return any(s.hablante for s in self.segmentos)

    def nombre(self, seg: Segmento) -> str | None:
        return self.hablantes.get(seg.hablante, seg.hablante) if seg.hablante else None

    def a_dict(self) -> dict:
        return {
            "idioma": self.idioma,
            "duracion": self.duracion,
            "hablantes": self.hablantes,
            "segmentos": [vars(s) for s in self.segmentos],
        }

    @classmethod
    def desde_dict(cls, d: dict) -> "Transcripcion":
        return cls(
            [Segmento(**s) for s in d["segmentos"]], d.get("idioma"), d.get("duracion", 0.0), d.get("hablantes") or {}
        )


class MotorFasterWhisper:
    """Transcribe en local con faster-whisper (CTranslate2). Funciona bien en CPU con int8."""

    def __init__(self, cfg: dict):
        from faster_whisper import WhisperModel  # import diferido: carga pesada

        self.cfg = cfg
        self.modelo = WhisperModel(
            cfg["modelo"],
            device=cfg["dispositivo"],
            compute_type=cfg["tipo_computo"],
            cpu_threads=cfg.get("hilos") or 0,
        )

    def transcribir(self, ruta: Path, al_avanzar=None) -> Transcripcion:
        segmentos_it, info = self.modelo.transcribe(
            str(ruta),
            language=self.cfg.get("idioma") or None,
            vad_filter=bool(self.cfg.get("vad", True)),
            beam_size=5,
            word_timestamps=bool(self.cfg.get("palabras", False)),
        )
        resultado = Transcripcion(idioma=info.language, duracion=info.duration)
        for s in segmentos_it:  # es un generador: la transcripción ocurre aquí
            palabras = [[w.start, w.end, w.word] for w in s.words] if s.words else None
            resultado.segmentos.append(Segmento(s.start, s.end, s.text.strip(), palabras=palabras))
            if al_avanzar and info.duration:
                al_avanzar(min(s.end / info.duration, 1.0))
        return resultado


class MotorWhisperCpp:
    """Llama al ejecutable whisper-cli de whisper.cpp (útil para GPU AMD vía Vulkan)."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.exe = cfg["whisper_cpp"]["ejecutable"]
        self.modelo = cfg["whisper_cpp"]["modelo"]

    def transcribir(self, ruta: Path, al_avanzar=None) -> Transcripcion:
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "audio.wav"
            # whisper.cpp espera WAV 16 kHz mono
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(ruta), "-ar", "16000", "-ac", "1", str(wav)],
                check=True,
            )
            base = Path(tmp) / "salida"
            cmd = [self.exe, "-m", self.modelo, "-f", str(wav), "-oj", "-of", str(base)]
            if self.cfg.get("idioma"):
                cmd += ["-l", self.cfg["idioma"]]
            if self.cfg.get("hilos"):
                cmd += ["-t", str(self.cfg["hilos"])]
            subprocess.run(cmd, check=True, capture_output=True)
            datos = json.loads(base.with_suffix(".json").read_text(encoding="utf-8"))

        segmentos = [
            Segmento(t["offsets"]["from"] / 1000, t["offsets"]["to"] / 1000, t["text"].strip())
            for t in datos.get("transcription", [])
            if t["text"].strip()
        ]
        duracion = segmentos[-1].fin if segmentos else 0.0
        return Transcripcion(segmentos, self.cfg.get("idioma"), duracion)


def crear_motor(cfg: dict):
    motor = cfg.get("motor", "faster-whisper")
    if motor == "faster-whisper":
        return MotorFasterWhisper(cfg)
    if motor == "whisper.cpp":
        return MotorWhisperCpp(cfg)
    raise ValueError(f"Motor de transcripción desconocido: {motor}")
