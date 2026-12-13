"""Construye dist/MessagesAI.exe con PyInstaller.

Uso (en Windows, con el entorno virtual activado):
    pip install -r requirements.txt pyinstaller
    python -m scripts.build_exe
"""
from __future__ import annotations

import os
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
SEP = os.pathsep  # ';' en Windows


def main() -> None:
    os.chdir(ROOT)
    PyInstaller.__main__.run([
        "launcher.py",
        "--name", "MessagesAI",
        "--onefile",
        "--console",            # ventana con los logs; cerrarla detiene el programa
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
        "--collect-submodules", "uvicorn",
        "--collect-submodules", "app",
    ])
    exe = ROOT / "dist" / "MessagesAI.exe"
    print(f"\nListo: {exe} ({exe.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
