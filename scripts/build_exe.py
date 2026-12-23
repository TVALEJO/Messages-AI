"""Construye dist/MessagesAI.exe con PyInstaller.

Uso (en Windows, con el entorno virtual activado):
    pip install -r requirements.txt pyinstaller
    python -m scripts.build_exe                  # sin app de Kick integrada (desarrollo)
    python -m scripts.build_exe --require-kick   # build oficial: exige KICK_CLIENT_ID/SECRET

Si las variables de entorno KICK_CLIENT_ID y KICK_CLIENT_SECRET existen, se integran en el
.exe (ver app/kick_builtin.py) para que los usuarios solo pulsen «Conectar con Kick».
GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET (cliente "Desktop app") activan el login con Google.
El archivo temporal app/_kick_builtin.py se borra al terminar y nunca se sube a git.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
SEP = os.pathsep  # ';' en Windows


def main() -> None:
    os.chdir(ROOT)
    from app.kick_builtin import render_module

    cid = os.environ.get("KICK_CLIENT_ID", "").strip()
    secret = os.environ.get("KICK_CLIENT_SECRET", "").strip()
    gen = ROOT / "app" / "_kick_builtin.py"
    gid = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    gsecret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if cid and secret:
        gen.write_text(render_module(cid, secret, gid, gsecret), encoding="utf-8")
        print("App de Kick integrada en el .exe." + (" Login con Google integrado." if gid else
              " (Sin GOOGLE_CLIENT_ID: el .exe no ofrecerá sincronizar con Google.)"))
    elif "--require-kick" in sys.argv:
        raise SystemExit("Faltan KICK_CLIENT_ID / KICK_CLIENT_SECRET (secretos del repositorio).")
    else:
        print("AVISO: sin KICK_CLIENT_ID/SECRET: el .exe necesitará un .env con ellos.")
    try:
        _pyinstaller()
    finally:
        gen.unlink(missing_ok=True)
    exe = ROOT / "dist" / "MessagesAI.exe"
    print(f"\nListo: {exe} ({exe.stat().st_size / 1e6:.0f} MB)")


def _pyinstaller() -> None:
    PyInstaller.__main__.run([
        "launcher.py",
        "--name", "MessagesAI",
        "--onefile",
        "--icon", str(ROOT / "static" / "logo.ico"),
        "--windowed",           # sin ventana de consola; se cierra desde el panel (Ajustes)
        "--noconfirm",
        "--clean",
        "--paths", str(ROOT),
        "--add-data", f"static{SEP}static",
        "--add-data", f".env.example{SEP}.",
        # Paquetes que cargan módulos o binarios de forma dinámica
        "--collect-all", "streamlink",
        "--collect-all", "yt_dlp",
        "--collect-all", "curl_cffi",
        "--collect-all", "ctranslate2",
        "--collect-data", "faster_whisper",
        "--collect-data", "tzdata",
        "--collect-submodules", "uvicorn",
        "--collect-submodules", "app",
        "--hidden-import", "app._kick_builtin",
    ])


if __name__ == "__main__":
    main()
