"""Deja constancia en app.log de cómo se cerró la app (cierre normal o de golpe)."""
from __future__ import annotations

import faulthandler
import logging
from pathlib import Path

log = logging.getLogger("kickcomment")
_keep: list = []   # referencias que deben seguir vivas (archivo de fallos)


def _marker(data_dir: Path) -> Path:
    return data_dir / "running.flag"


def started(data_dir: Path) -> bool:
    """Marca la app como abierta. Devuelve True si la vez anterior se cerró de golpe."""
    m = _marker(data_dir)
    crashed = m.exists()
    if crashed:
        log.warning("La última vez la app se cerró de golpe (fallo, falta de memoria, proceso terminado o PC apagado). "
                    "Si fue un fallo interno, el detalle está en data/logs/crash.log")
    m.write_text("1", encoding="utf-8")
    try:
        f = open(data_dir / "logs" / "crash.log", "a", encoding="utf-8")  # noqa: SIM115 - abierto hasta el final
        faulthandler.enable(f)
        _keep.append(f)
    except OSError:
        pass
    return crashed


def stopped(data_dir: Path, why: str = "cierre normal") -> None:
    if _marker(data_dir).exists():
        _marker(data_dir).unlink(missing_ok=True)
        log.info("App cerrada: %s", why)

