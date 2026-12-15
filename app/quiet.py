"""Para no molestar mientras juegas: ninguna ventana de consola y prioridad baja en Windows."""
from __future__ import annotations

import os
import subprocess
import sys

_CREATE_NEW_CONSOLE, _DETACHED, _NO_WINDOW = 0x10, 0x8, 0x08000000
_BELOW_NORMAL = 0x4000


def child_flags(flags: int) -> int:
    """Los programas auxiliares (ffmpeg, streamlink, git...) no abren ventana, salvo que se pida una."""
    return flags if flags & (_CREATE_NEW_CONSOLE | _DETACHED) else flags | _NO_WINDOW


def setup() -> None:
    # El .exe sin ventana no tiene salida estándar: sin esto, uvicorn y algunas librerías fallan al usarla
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
    if sys.platform != "win32":
        return
    if not getattr(subprocess.Popen, "_quiet", False):
        original = subprocess.Popen.__init__

        def init(self, *args, **kwargs):
            if len(args) < 14:  # creationflags es el 14.º argumento posicional; siempre se usa por nombre
                kwargs["creationflags"] = child_flags(kwargs.get("creationflags", 0))
            original(self, *args, **kwargs)

        subprocess.Popen.__init__ = init  # también lo usan asyncio, streamlink y yt-dlp
        subprocess.Popen._quiet = True
    try:
        import ctypes

        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), _BELOW_NORMAL)  # la heredan los auxiliares
    except Exception:  # noqa: BLE001 - solo es una mejora
        pass
