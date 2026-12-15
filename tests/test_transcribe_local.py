"""Whisper local: el audio de la captura se lee sin PyAV (sus versiones nuevas rompen faster-whisper)."""
import asyncio
import wave

import pytest

from app.config import Settings
from app.media.transcribe import LocalWhisper, load_wav


def _wav(path, rate=16000, frames=16000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x40" * frames)
    return path


def test_load_wav(tmp_path):
    a = load_wav(_wav(tmp_path / "a.wav"))
    assert a.shape == (16000,) and a.dtype == "float32" and a[0] == 0.5
    with pytest.raises(RuntimeError, match="16 kHz"):
        load_wav(_wav(tmp_path / "b.wav", rate=44100))


def test_whisper_receives_samples_not_a_path(tmp_path):
    class Model:
        def transcribe(self, audio, **kw):
            assert audio.shape == (16000,)
            return [type("S", (), {"text": " hola "})()], None

    t = LocalWhisper(Settings(_env_file=None, data_dir=tmp_path))
    t._model = Model()
    assert asyncio.run(t.transcribe(_wav(tmp_path / "a.wav"), 1)) == ("hola", 0.0)
