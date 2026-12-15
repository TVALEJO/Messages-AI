"""Transcripción: Whisper local (faster-whisper) o cualquier API compatible con OpenAI
(/audio/transcriptions): OpenAI, Groq, Together, Ollama o una URL propia."""
from __future__ import annotations

import asyncio
import logging
import wave
from pathlib import Path
from typing import Protocol

from ..config import Settings

log = logging.getLogger(__name__)


class Transcriber(Protocol):
    async def transcribe(self, audio: Path, seconds: int) -> tuple[str, float]:
        """Devuelve (texto, coste_usd)."""


def load_wav(path: Path):
    """Lee el WAV de la captura (PCM de 16 bits, 16 kHz, mono) como lo espera Whisper.

    Así no se usa el lector de archivos de faster-whisper, que llama a PyAV con un argumento
    (`metadata_errors`) que las versiones nuevas de PyAV ya no aceptan.
    """
    import numpy as np

    with wave.open(str(path), "rb") as w:
        if (w.getsampwidth(), w.getframerate(), w.getnchannels()) != (2, 16000, 1):
            raise RuntimeError("El audio capturado no tiene el formato esperado (WAV 16 kHz mono)")
        data = w.readframes(w.getnframes())
    return np.frombuffer(data[:len(data) // 2 * 2], dtype="<i2").astype("float32") / 32768.0


class NoTranscriber:
    async def transcribe(self, audio: Path, seconds: int) -> tuple[str, float]:
        return "", 0.0


class LocalWhisper:
    """Un único modelo compartido entre sesiones; un lock evita saturar CPU/GPU."""

    def __init__(self, s: Settings) -> None:
        self._s = s
        self._model = None
        self._lock = asyncio.Lock()

    def _load(self):
        if self._model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise RuntimeError(
                    "faster-whisper no está instalado: pip install faster-whisper "
                    "(o usa TRANSCRIBER=groq / openai)"
                ) from exc
            device = self._s.whisper_device
            log.info("Cargando Whisper local '%s' (%s)...", self._s.whisper_local_model, device)
            self._model = WhisperModel(
                self._s.whisper_local_model,
                device=device,
                compute_type="int8" if device in ("cpu", "auto") else "float16",
            )
        return self._model

    def _run(self, audio: Path) -> str:
        model = self._load()
        samples = load_wav(audio)
        if not len(samples):
            return ""
        segments, _info = model.transcribe(samples, vad_filter=True, beam_size=1)
        return " ".join(seg.text.strip() for seg in segments).strip()

    async def transcribe(self, audio: Path, seconds: int) -> tuple[str, float]:
        async with self._lock:
            return await asyncio.to_thread(self._run, audio), 0.0


class OpenAICompatTranscriber:
    def __init__(self, s: Settings, client=None) -> None:
        self._model = s.resolved_transcribe_model()
        self._price = s.resolved_transcribe_price()
        if client is None:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(api_key=s.resolved_transcribe_key(),
                                 base_url=s.resolved_transcribe_base_url(), timeout=60.0)
        self._client = client

    async def transcribe(self, audio: Path, seconds: int) -> tuple[str, float]:
        with audio.open("rb") as f:
            res = await self._client.audio.transcriptions.create(model=self._model, file=f)
        return (getattr(res, "text", "") or "").strip(), seconds / 60 * self._price


def build_transcriber(s: Settings) -> Transcriber:
    if s.transcriber == "local":
        return LocalWhisper(s)
    if s.transcriber == "none":
        return NoTranscriber()
    return OpenAICompatTranscriber(s)
