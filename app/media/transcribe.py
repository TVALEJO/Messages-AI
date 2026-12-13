"""Transcripción: Whisper local (faster-whisper) o API de OpenAI."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Protocol

from ..config import Settings

log = logging.getLogger(__name__)


class Transcriber(Protocol):
    async def transcribe(self, audio: Path, seconds: int) -> tuple[str, float]:
        """Devuelve (texto, coste_usd)."""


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
                    "(o usa TRANSCRIBER=openai)"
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
        segments, _info = model.transcribe(str(audio), vad_filter=True, beam_size=1)
        return " ".join(seg.text.strip() for seg in segments).strip()

    async def transcribe(self, audio: Path, seconds: int) -> tuple[str, float]:
        async with self._lock:
            return await asyncio.to_thread(self._run, audio), 0.0


class OpenAITranscriber:
    def __init__(self, s: Settings) -> None:
        from openai import AsyncOpenAI

        self._s = s
        self._client = AsyncOpenAI(api_key=s.openai_api_key.get_secret_value())

    async def transcribe(self, audio: Path, seconds: int) -> tuple[str, float]:
        with audio.open("rb") as f:
            res = await self._client.audio.transcriptions.create(
                model=self._s.openai_transcribe_model, file=f
            )
        cost = seconds / 60 * self._s.openai_transcribe_price_per_min
        return (res.text or "").strip(), cost


def build_transcriber(s: Settings) -> Transcriber:
    if s.transcriber == "local":
        return LocalWhisper(s)
    if s.transcriber == "openai":
        return OpenAITranscriber(s)
    return NoTranscriber()
