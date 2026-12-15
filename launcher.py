"""Lanzador de Messages AI: punto de entrada del .exe (también vale con `python launcher.py`).

- Abre el panel en el navegador; todo se configura ahí (Conectar con Kick, elegir la IA).
  No hay que editar ningún archivo: la app de Kick viene integrada en el .exe oficial y la
  clave de cifrado se genera sola en data/secret.key.
- `.env` sigue siendo opcional para usuarios avanzados.
- Si ya está abierto, solo abre el panel en el navegador.
- `MessagesAI.exe --selftest` comprueba que el ejecutable trae todo lo necesario.
"""
from __future__ import annotations

import os
import shutil
import socket
import sys
import traceback
import webbrowser
from pathlib import Path

from app import quiet

TITLE = "Messages AI"


def _msg(text: str, error: bool = False) -> None:
    print(text)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10 if error else 0x40)
        except Exception:  # noqa: BLE001
            pass


def _port_in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def selftest() -> int:
    from app.config import BASE_DIR, FROZEN, RESOURCE_DIR

    checks: list[tuple[str, bool, str]] = []

    def check(name: str, fn) -> None:
        try:
            detail = fn() or ""
            checks.append((name, True, str(detail)))
        except Exception as exc:  # noqa: BLE001
            checks.append((name, False, f"{type(exc).__name__}: {exc}"))

    check("interfaz web (static/index.html)", lambda: (RESOURCE_DIR / "static" / "index.html").stat().st_size)
    check("plantilla .env.example", lambda: (RESOURCE_DIR / ".env.example").stat().st_size)

    def _kick():
        from app import kick_builtin

        return "integrada" if kick_builtin.CLIENT_ID else "no integrada (necesita .env)"

    check("app de Kick", _kick)

    def _sl():
        from streamlink import Streamlink

        name, _cls, _url = Streamlink().resolve_url("https://kick.com/ejemplo")
        assert name == "kick", name
        return "plugin kick OK"

    check("streamlink + plugin de Kick", _sl)

    def _yt():
        from yt_dlp.extractor.kick import KickIE

        return KickIE.IE_NAME

    check("yt-dlp + extractor de Kick", _yt)

    def _fw():
        import faster_whisper

        assets = Path(faster_whisper.__file__).parent / "assets"
        assert any(assets.iterdir()), "faltan assets (VAD)"
        # Recorre el camino real hasta el detector de voz (sin descargar el modelo de Whisper)
        import tempfile
        import wave

        from faster_whisper.vad import get_speech_timestamps

        from app.media.transcribe import load_wav

        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "t.wav"
            with wave.open(str(wav), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(bytes(64000))
            assert get_speech_timestamps(load_wav(wav)) == []
        return "lectura de audio y detector de voz OK"

    check("faster-whisper (transcripción local)", _fw)
    check("anthropic SDK", lambda: __import__("anthropic").__version__)
    check("openai SDK", lambda: __import__("openai").__version__)
    check("servidor web", lambda: __import__("app.main").__name__)
    check("ffmpeg (externo)", lambda: shutil.which("ffmpeg") or (_ for _ in ()).throw(FileNotFoundError(
        "no está en el PATH: winget install Gyan.FFmpeg, o copia ffmpeg.exe junto a MessagesAI.exe")))

    from app.version import __version__
    print(f"Messages AI v{__version__} · autodiagnóstico (empaquetado={FROZEN}, carpeta={BASE_DIR})")
    lines = [f"  [{'OK ' if ok else 'ERR'}] {name}: {detail}" for name, ok, detail in checks]
    print("\n".join(lines))
    out = os.environ.get("MESSAGESAI_SELFTEST_OUT")  # el .exe no tiene consola: el resultado va a un archivo
    if out:
        Path(out).write_text("\n".join(lines), encoding="utf-8")
    required_ok = all(ok for name, ok, _ in checks if not name.startswith("ffmpeg"))
    return 0 if required_ok else 1


def main() -> int:
    quiet.setup()
    if "--apply-update" in sys.argv:  # el exe nuevo aplica su propia actualización
        from app.update_helper import main as apply_update

        return apply_update(sys.argv[sys.argv.index("--apply-update") + 1:])
    if "--selftest" in sys.argv:
        return selftest()

    from app.config import BASE_DIR

    # ffmpeg.exe junto al .exe tiene prioridad si no configuraste FFMPEG_PATH
    local_ffmpeg = BASE_DIR / "ffmpeg.exe"
    if local_ffmpeg.exists() and "FFMPEG_PATH" not in os.environ:
        os.environ["FFMPEG_PATH"] = str(local_ffmpeg)

    from app.config import get_settings

    s = get_settings()
    if s.missing_kick():
        print("AVISO: esta copia no trae la app de Kick integrada. Descarga el .exe oficial desde\n"
              "       https://github.com/TVALEJO/messages-ai/releases/latest")

    url = f"http://localhost:{s.port}/"
    if _port_in_use(s.port):
        print("Messages AI ya está abierto; abro el panel.")
        webbrowser.open(url)
        return 0

    if not (shutil.which(s.ffmpeg_path) or Path(s.ffmpeg_path).exists()):
        print("AVISO: no encuentro ffmpeg. Sin él no se puede capturar el stream.\n"
              "       Instálalo con:  winget install Gyan.FFmpeg   (o copia ffmpeg.exe junto a este programa)")

    print(f"Messages AI arrancando en {url}  (se cierra desde el panel, en Ajustes)")
    from app.main import run

    run()
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        if exc.code not in (0, None) and not isinstance(exc.code, int):
            print(exc.code)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        _msg("Messages AI se cerró por un error. Revisa data/logs/app.log.", error=True)
        code = 1
    sys.exit(code)
