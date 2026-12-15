"""Transcripción: Whisper local (faster-whisper) o cualquier API compatible con OpenAI
(/audio/transcriptions): OpenAI, Groq, Together, Ollama o una URL propia."""
from __future__ import annotations

import asyncio
import base64
import logging
import sys
import time
import wave
from pathlib import Path
from typing import Protocol

from ..ai import costs
from ..config import Settings

log = logging.getLogger(__name__)

SIZES = ("tiny", "base", "small", "medium", "large-v3")  # de más ligero a más pesado
SLOW_S = 12            # si transcribir ~20 s tarda más que esto, se pasa a un modelo más ligero
LOW_RAM_MB = 1500      # con menos memoria libre no se carga nada más pesado que «base»
CLOUD_ORDER = ("groq", "gemini", "openai")   # proveedores del pool que saben transcribir


def free_ram_mb() -> float | None:
    """Memoria libre del PC (solo Windows)."""
    if sys.platform != "win32":
        return None
    import ctypes

    class Mem(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ("total", "avail", "tpage", "apage", "tvirt", "avirt", "aext")]

    m = Mem()
    m.length = ctypes.sizeof(m)
    return m.avail / 1e6 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)) else None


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
        self._size = s.whisper_local_model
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
            ram = free_ram_mb()
            if ram is not None and ram < LOW_RAM_MB and self._size in SIZES[2:]:
                log.info("Quedan %d MB de memoria libre: uso el Whisper ligero", ram)
                self._size = "base"
            log.info("Cargando Whisper local '%s' (%s)...", self._size, device)
            self._model = WhisperModel(
                self._size,
                device=device,
                compute_type="int8" if device in ("cpu", "auto") else "float16",
            )
        return self._model

    def _run(self, audio: Path) -> str:
        model = self._load()
        samples = load_wav(audio)
        if not len(samples):
            return ""
        t0 = time.monotonic()
        segments, _info = model.transcribe(samples, vad_filter=True, beam_size=1,
                                             # sin reintentos: con ruido tardaba varias veces más
                                             temperature=0, condition_on_previous_text=False)
        text = " ".join(seg.text.strip() for seg in segments).strip()
        self._adapt(time.monotonic() - t0)
        return text

    def _adapt(self, took: float) -> None:
        """Si el PC va justo (p. ej. jugando a la vez), el siguiente ciclo usa un modelo más ligero."""
        if took > SLOW_S and self._size in SIZES[1:]:
            lighter = SIZES[SIZES.index(self._size) - 1]
            log.info("Whisper '%s' tardó %.0f s: paso a '%s'", self._size, took, lighter)
            self._size, self._model = lighter, None

    async def prepare(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._load)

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


class GeminiTranscriber:
    """Gemini no tiene /audio/transcriptions: el audio va dentro de un mensaje (input_audio).

    Formato: https://ai.google.dev/gemini-api/docs/openai (Audio understanding).
    """

    PROMPT = ("Transcribe literalmente lo que se dice en este audio, en su idioma. Devuelve solo el texto, "
              "sin comentarios. Si no hay voz o no se entiende nada, responde solo: (nada)")

    def __init__(self, s: Settings, client=None) -> None:
        self._s = s
        self._model = s.resolved_ai_model()
        if client is None:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(api_key=s.resolved_ai_key(), base_url=s.resolved_ai_base_url(), timeout=60.0)
        self._client = client

    async def transcribe(self, audio: Path, seconds: int) -> tuple[str, float]:
        data = base64.standard_b64encode(audio.read_bytes()).decode()
        res = await self._client.chat.completions.create(model=self._model, messages=[{"role": "user", "content": [
            {"type": "text", "text": self.PROMPT},
            {"type": "input_audio", "input_audio": {"data": data, "format": "wav"}},
        ]}])
        text = ((res.choices[0].message.content if res.choices else "") or "").strip()
        u = getattr(res, "usage", None)
        cost = costs.cost_of(self._s, self._model, getattr(u, "prompt_tokens", 0) or 0,
                             getattr(u, "completion_tokens", 0) or 0)
        return ("" if text.lower().strip(".") == "(nada)" else text), cost


class AutoTranscriber:
    """Transcribe con las keys del pool que saben hacerlo (rápido y sin cargar el PC) y, si no hay
    ninguna o fallan, con Whisper en el PC."""

    def __init__(self, clouds: list[tuple[str, Transcriber]], local) -> None:
        self._clouds, self._local = clouds, local
        self._rest: dict[int, float] = {}   # posición -> hasta cuándo descansa

    async def prepare(self) -> None:
        if not self._clouds and hasattr(self._local, "prepare"):
            await self._local.prepare()

    async def transcribe(self, audio: Path, seconds: int) -> tuple[str, float]:
        from ..ai.pool import classify

        for i, (name, t) in enumerate(self._clouds):
            if self._rest.get(i, 0) > time.time():
                continue
            try:
                return await t.transcribe(audio, seconds)
            except Exception as exc:  # noqa: BLE001 - se prueba la siguiente opción
                why, rest = classify(exc) or (type(exc).__name__, 600)
                self._rest[i] = time.time() + rest
                log.warning("Transcripción con %s falló (%s); pruebo otra opción", name, why)
        return await self._local.transcribe(audio, seconds)


def _cloud_transcribers(s: Settings, entries: list[dict], auto: bool) -> list[tuple[str, Transcriber]]:
    from pydantic import SecretStr

    from ..ai.pool import entry_settings

    active = [e for e in entries if e.get("enabled", True)]
    if not auto:
        active = active[:1]  # pool automático desactivado: solo la key principal
    out: list[tuple[str, Transcriber]] = []
    for e in sorted((e for e in active if e["provider"] in CLOUD_ORDER), key=lambda e: CLOUD_ORDER.index(e["provider"])):
        if e["provider"] == "gemini":
            out.append(("Gemini", GeminiTranscriber(entry_settings(s, e))))
        else:
            es = s.model_copy(update={"transcriber": e["provider"], "transcribe_api_key": SecretStr(e.get("key", "")),
                                      "transcribe_model": "", "transcribe_base_url": ""})
            out.append((es.transcribe_preset.label, OpenAICompatTranscriber(es)))
    return out


def build_transcriber(s: Settings, entries: list[dict] | None = None, auto: bool = True) -> Transcriber:
    local = LocalWhisper(s) if s.local_whisper else NoTranscriber()
    if s.transcriber == "auto":
        clouds = _cloud_transcribers(s, entries or [], auto)
        return AutoTranscriber(clouds, local) if clouds or s.local_whisper else local
    if s.transcriber == "local":
        return local
    if s.transcriber == "none":
        return NoTranscriber()
    return OpenAICompatTranscriber(s)
