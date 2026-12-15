"""Abre una ventana privada del navegador para iniciar sesión con OTRA cuenta de Kick.

Así no hace falta cerrar la sesión de Kick que ya tienes abierta ni crear apps nuevas:
la ventana privada no comparte cookies, y Kick pide usuario y contraseña de cero.
Se usa el primer navegador instalado de esta lista, con su opción oficial de ventana privada.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)

# (nombre, ejecutable en Windows relativo a Program Files/LocalAppData, nombre en PATH, opción)
_BROWSERS = [
    ("Chrome", r"Google\Chrome\Application\chrome.exe", "google-chrome", "--incognito"),
    ("Edge", r"Microsoft\Edge\Application\msedge.exe", "microsoft-edge", "--inprivate"),
    ("Brave", r"BraveSoftware\Brave-Browser\Application\brave.exe", "brave-browser", "--incognito"),
    ("Firefox", r"Mozilla Firefox\firefox.exe", "firefox", "-private-window"),
]


def find_private_browser() -> tuple[str, str, str] | None:
    """(nombre, ruta, opción) del primer navegador encontrado."""
    roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    for name, win_rel, path_name, flag in _BROWSERS:
        if sys.platform == "win32":
            for root in filter(None, roots):
                exe = Path(root) / win_rel
                if exe.exists():
                    return name, str(exe), flag
        found = shutil.which(path_name)
        if found:
            return name, found, flag
    return None


def open_profile(url: str, profile: Path) -> str | None:
    """Abre `url` en un perfil de navegador propio (una carpeta por cuenta), que recuerda su sesión de Kick."""
    found = find_private_browser()
    if not found:
        return None
    name, exe, _ = found
    profile.mkdir(parents=True, exist_ok=True)
    args = ["-no-remote", "-profile", str(profile), url] if name == "Firefox" else [
        f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", url]
    try:
        subprocess.Popen([exe, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        log.warning("No se pudo abrir %s: %s", name, exc)
        return None
    return name


def open_private(url: str) -> str | None:
    """Abre `url` en una ventana privada. Devuelve el nombre del navegador o None."""
    found = find_private_browser()
    if not found:
        return None
    name, exe, flag = found
    try:
        subprocess.Popen([exe, flag, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        log.warning("No se pudo abrir %s en modo privado: %s", name, exc)
        return None
    return name
