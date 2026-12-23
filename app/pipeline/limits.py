"""Anti-spam: límite por hora, intervalos con jitter y detección de repeticiones."""
from __future__ import annotations

import random
import re
import time
from collections import deque
from datetime import datetime
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

from ..models import SessionConfig

_WORD = re.compile(r"\w+", re.UNICODE)


def next_delay(min_s: int, max_s: int, floor_s: int, rng: random.Random | None = None) -> float:
    """Intervalo aleatorio con distribución triangular (más natural que uniforme)."""
    rng = rng or random
    lo = max(min_s, floor_s)
    hi = max(max_s, lo)
    mode = lo + (hi - lo) * 0.4
    return rng.triangular(lo, hi, mode)


def in_schedule(cfg: SessionConfig, now: float | None = None) -> bool:
    if not cfg.schedule_on:
        return True
    try:
        tz = ZoneInfo(cfg.timezone) if cfg.timezone else None
    except (KeyError, ValueError, OSError):
        tz = None  # zona desconocida: la hora del equipo
    t = datetime.fromtimestamp(now or time.time(), tz)
    hhmm, today, yesterday = t.strftime("%H:%M"), str(t.weekday()), str((t.weekday() - 1) % 7)
    start, end, days = cfg.schedule_start, cfg.schedule_end, cfg.schedule_days
    if start < end:
        return today in days and start <= hhmm < end
    return (today in days and hhmm >= start) or (yesterday in days and hhmm < end)


class HourlyLimiter:
    """Ventana deslizante de 1 h, en memoria (se re-siembra desde la BD al arrancar)."""

    def __init__(self, max_per_hour: int, history: list[float] | None = None) -> None:
        self.max_per_hour = max_per_hour
        self._ts: deque[float] = deque(sorted(history or []))

    def _purge(self, now: float) -> None:
        while self._ts and now - self._ts[0] >= 3600:
            self._ts.popleft()

    def allowed(self, now: float | None = None) -> bool:
        now = now or time.time()
        self._purge(now)
        return len(self._ts) < self.max_per_hour

    def wait(self, now: float | None = None) -> float:
        """Segundos hasta que se pueda volver a enviar (0 si ya se puede)."""
        now = now or time.time()
        self._purge(now)
        over = len(self._ts) - self.max_per_hour
        return max(0.0, self._ts[over] + 3600 - now) if over >= 0 and self._ts else 0.0

    def record(self, now: float | None = None) -> None:
        self._ts.append(now or time.time())

    def count(self, now: float | None = None) -> int:
        self._purge(now or time.time())
        return len(self._ts)


def _norm(t: str) -> str:
    return " ".join(_WORD.findall(t.lower()))


class RecentMemory:
    """Memoria de los últimos comentarios para no repetirse."""

    def __init__(self, size: int = 20, threshold: float = 0.72) -> None:
        self._items: deque[str] = deque(maxlen=size)
        self._threshold = threshold

    def add(self, text: str) -> None:
        self._items.append(text)

    def items(self) -> list[str]:
        return list(self._items)

    def is_repetitive(self, text: str) -> bool:
        n = _norm(text)
        if not n:
            return True
        words = set(n.split())
        for prev in self._items:
            p = _norm(prev)
            if SequenceMatcher(None, n, p).ratio() >= self._threshold:
                return True
            pw = set(p.split())
            if words and pw and len(words & pw) / len(words | pw) >= 0.7:
                return True
        return False
