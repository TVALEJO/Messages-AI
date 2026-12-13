"""Lanzador de Messages AI: punto de entrada del .exe (también vale con `python launcher.py`).

- Primer arranque: crea `.env` junto al .exe con la clave de cifrado ya generada y lo abre
  en el Bloc de notas para que pongas tus credenciales.
- Si falta algo en `.env`, lo dice y vuelve a abrirlo.
- Si ya está abierto, solo abre el panel en el navegador.
- `MessagesAI.exe --selftest` comprueba que el ejecutable trae todo lo necesario.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import traceback
import webbrowser
from pathlib import Path

TITLE = "Messages AI"


def _msg(text: str, error: bool = False) -> None:
    print(text)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10 if error else 0x40)
        except Exception:  # noqa: BLE001
            pass


def _edit(path: Path) -> None:
    try:
        if sys.platform == "win32":
            subprocess.Popen(["notepad.exe", str(path)])
        else:
            webbrowser.open(path.as_uri())
    except OSError:
        pass


def _port_in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _first_run(env: Path, template: Path) -> None:
    from cryptography.fernet import Fernet

    text = template.read_text(encoding="utf-8") if template.exists() else "TOKEN_ENCRYPTION_KEY=\n"
    key = Fernet.generate_key().decode()
    text = text.replace("TOKEN_ENCRYPTION_KEY=\n", f"TOKEN_ENCRYPTION_KEY={key}\n", 1)
    env.write_text(text, encoding="utf-8")
    _edit(env)
    _msg(
        "Primer arranque: he creado el archivo de configuración\n\n"
        f"{env}\n\n"
        "Ya tiene la clave de cifrado generada. Rellena KICK_CLIENT_ID, KICK_CLIENT_SECRET, "
        "AI_PROVIDER, AI_API_KEY y AI_MODEL, guarda y vuelve a abrir Messages AI.\n\n"
        "Guarda una copia de TOKEN_ENCRYPTION_KEY: sin ella tendrás que reconectar las cuentas."
    )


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
        return "OK"

    check("faster-whisper (transcripción local)", _fw)
    check("anthropic SDK", lambda: __import__("anthropic").__version__)
    check("openai SDK", lambda: __import__("openai").__version__)
    check("servidor web", lambda: __import__("app.main").__name__)
    check("ffmpeg (externo)", lambda: shutil.which("ffmpeg") or (_ for _ in ()).throw(FileNotFoundError(
        "no está en el PATH: winget install Gyan.FFmpeg, o copia ffmpeg.exe junto a MessagesAI.exe")))

    from app.version import __version__
    print(f"Messages AI v{__version__} · autodiagnóstico (empaquetado={FROZEN}, carpeta={BASE_DIR})")
    for name, ok, detail in checks:
        print(f"  [{'OK ' if ok else 'ERR'}] {name}: {detail}")
    required_ok = all(ok for name, ok, _ in checks if not name.startswith("ffmpeg"))
    return 0 if required_ok else 1


def main() -> int:
    from app.config import BASE_DIR, RESOURCE_DIR

    if "--selftest" in sys.argv:
        return selftest()

    env = BASE_DIR / ".env"
    if not env.exists():
        _first_run(env, RESOURCE_DIR / ".env.example")
        return 0

    # ffmpeg.exe junto al .exe tiene prioridad si no configuraste FFMPEG_PATH
    local_ffmpeg = BASE_DIR / "ffmpeg.exe"
    if local_ffmpeg.exists() and "FFMPEG_PATH" not in os.environ:
        os.environ["FFMPEG_PATH"] = str(local_ffmpeg)

    from app.config import get_settings

    s = get_settings()
    missing = s.missing_required()
    if missing:
        _edit(env)
        _msg("Falta configurar en .env:\n\n- " + "\n- ".join(missing) + "\n\nRellénalo, guarda y vuelve a abrir.",
             error=True)
        return 1

    url = f"http://localhost:{s.port}/"
    if _port_in_use(s.port):
        print("Messages AI ya está abierto; abro el panel.")
        webbrowser.open(url)
        return 0

    if not (shutil.which(s.ffmpeg_path) or Path(s.ffmpeg_path).exists()):
        print("AVISO: no encuentro ffmpeg. Sin él no se puede capturar el stream.\n"
              "       Instálalo con:  winget install Gyan.FFmpeg   (o copia ffmpeg.exe junto a este programa)")

    print(f"Messages AI arrancando en {url}  (cierra esta ventana para detenerlo)")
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
        _msg("Messages AI se cerró por un error. Revisa la ventana de consola o data/logs/app.log.", error=True)
        code = 1
    if code and getattr(sys, "frozen", False) and "--selftest" not in sys.argv:
        input("\nPulsa Enter para cerrar...")
    sys.exit(code)
