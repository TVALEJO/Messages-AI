"""Pool de API keys: varias keys (del mismo o de distintos proveedores) que se reparten el trabajo.

- Se guarda cifrado dentro de data/user_settings.json (campo secreto «ai_pool»), así que también
  viaja con la sincronización de Google.
- La primera key activa es la **principal**. Se copia a los ajustes normales (ai_provider, ai_model,
  ai_api_key) para que el resto de la app (transcripción con la misma key, avisos de configuración)
  siga funcionando igual.
- Pool automático activado: las peticiones se reparten por turnos entre las keys activas y, si una
  falla por límite de uso, saldo, key no válida o caída del proveedor, se pasa a la siguiente y esa
  descansa un rato. Desactivado: solo se usa la principal.
- Una misma key no puede estar dos veces.
"""
from __future__ import annotations

import hashlib
import itertools
import logging
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pydantic import SecretStr

from .. import user_settings
from ..config import Settings
from .presets import PRESETS
from .providers import AIResult, VisionProvider, build_provider

log = logging.getLogger(__name__)

MAX_KEYS = 50
EDITABLE = ("label", "model", "enabled")


class DuplicateKey(ValueError):
    pass


class PoolError(ValueError):
    pass


# ----------------------------------------------------------------------------- guardado
def fingerprint(provider: str, key: str, base_url: str = "") -> str:
    """Identifica una key sin guardarla en claro. Las locales (sin key propia) se distinguen por URL."""
    key = key.strip()
    preset = PRESETS.get(provider)
    if not key or (preset and preset.local and key == preset.default_key):
        basis = f"local|{provider}|{base_url.strip().rstrip('/')}"
    else:
        basis = f"key|{key}"
    return hashlib.sha256(basis.encode()).hexdigest()[:24]


def mask(key: str) -> str:
    key = key.strip()
    if not key:
        return "sin key (local)"
    if len(key) <= 10:
        return key[:2] + "..." + key[-2:]
    return key[:6] + "..." + key[-4:]


def load(data_dir: Path, enc_key: str) -> tuple[list[dict], bool]:
    raw = user_settings.load(data_dir, enc_key)
    entries = [e for e in raw.get("ai_pool") or [] if isinstance(e, dict) and e.get("id") and e.get("provider")]
    return entries, bool(raw.get("ai_pool_auto", True))


def save(data_dir: Path, enc_key: str, entries: list[dict], auto: bool | None = None) -> None:
    """Guarda el pool y copia la key principal a los ajustes normales."""
    values: dict[str, Any] = {"ai_pool": entries}
    if auto is not None:
        values["ai_pool_auto"] = auto
    user_settings.save(data_dir, enc_key, {**values, **_primary_values(entries)})


def _primary_values(entries: list[dict]) -> dict[str, str]:
    primary = next((e for e in entries if e.get("enabled", True)), None)
    if not primary:
        return {"ai_api_key": ""}
    return {"ai_provider": primary["provider"], "ai_model": primary.get("model", ""),
            "ai_base_url": primary.get("base_url", ""), "ai_api_key": primary.get("key", "")}


def _entries_in(raw: dict[str, Any]) -> list[dict]:
    if "ai_pool" in raw:
        return [e for e in raw["ai_pool"] or [] if isinstance(e, dict) and e.get("id") and e.get("provider")]
    if raw.get("ai_api_key") and raw.get("ai_provider"):
        return [new_entry(raw["ai_provider"], raw["ai_api_key"], raw.get("ai_model", ""), raw.get("ai_base_url", ""))]
    return []


def merge_settings(main: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """Junta los ajustes de dos equipos: mandan los de `main` y se suman las keys de `extra` que falten."""
    out = {**main}
    if not main.get("transcriber"):  # proveedor, modelo y key van juntos: no se mezclan de dos equipos
        out.update({k: v for k, v in extra.items() if k.startswith("transcribe")})
    entries = _entries_in(main)
    added = False
    for e in _entries_in(extra):
        try:
            entries = add(entries, e)
            added = True
        except DuplicateKey:
            pass
        except PoolError:
            log.warning("El pool está lleno: no caben todas las keys de este equipo")
            break
    if added:
        out.update({"ai_pool": entries, **_primary_values(entries)})
    return out


def migrate(data_dir: Path, enc_key: str) -> bool:
    """Versiones anteriores tenían una sola key en los ajustes: pasa a ser la primera del pool."""
    raw = user_settings.load(data_dir, enc_key)
    if "ai_pool" in raw or not raw.get("ai_api_key") or not raw.get("ai_provider"):
        return False
    entry = new_entry(raw["ai_provider"], raw["ai_api_key"], raw.get("ai_model", ""), raw.get("ai_base_url", ""))
    save(data_dir, enc_key, [entry])
    log.info("La API key guardada pasa a ser la primera del pool")
    return True


def new_entry(provider: str, key: str, model: str = "", base_url: str = "", label: str = "") -> dict:
    return {"id": uuid.uuid4().hex[:10], "provider": provider, "key": key.strip(), "model": model.strip(),
            "base_url": base_url.strip(), "label": label.strip()[:60], "enabled": True, "added_at": time.time()}


def find_duplicate(entries: list[dict], provider: str, key: str, base_url: str = "") -> dict | None:
    fp = fingerprint(provider, key, base_url)
    return next((e for e in entries if fingerprint(e["provider"], e.get("key", ""), e.get("base_url", "")) == fp), None)


def add(entries: list[dict], entry: dict) -> list[dict]:
    if find_duplicate(entries, entry["provider"], entry.get("key", ""), entry.get("base_url", "")):
        raise DuplicateKey("Esta API ya existe en el pool")
    if len(entries) >= MAX_KEYS:
        raise PoolError(f"El pool admite como máximo {MAX_KEYS} keys")
    return entries + [entry]


def update(entries: list[dict], entry_id: str, changes: dict) -> list[dict]:
    out, found = [], None
    for e in entries:
        if e["id"] == entry_id:
            e = {**e, **{k: v for k, v in changes.items() if k in EDITABLE and v is not None}}
            e["label"] = str(e.get("label", ""))[:60]
            found = e
        out.append(e)
    if not found:
        raise KeyError("Esa key no está en el pool")
    if changes.get("primary"):
        out = [found] + [e for e in out if e["id"] != entry_id]
    return out


def remove(entries: list[dict], entry_id: str) -> list[dict]:
    out = [e for e in entries if e["id"] != entry_id]
    if len(out) == len(entries):
        raise KeyError("Esa key no está en el pool")
    HEALTH.pop(entry_id, None)
    return out


def entry_settings(s: Settings, e: dict) -> Settings:
    """Los mismos ajustes, pero con el proveedor, la key y el modelo de esta entrada."""
    return s.model_copy(update={"ai_provider": e["provider"], "ai_api_key": SecretStr(e.get("key", "")),
                                "ai_model": e.get("model", ""), "ai_base_url": e.get("base_url", "")})


# ----------------------------------------------------------------------------- salud de cada key
@dataclass
class KeyHealth:
    uses: int = 0
    failures: int = 0
    last_used: float = 0.0
    last_error: str = ""
    cooldown_until: float = 0.0
    errors_in_row: int = 0

    def cooling(self, now: float | None = None) -> float:
        return max(0.0, self.cooldown_until - (now or time.time()))

    def public(self) -> dict:
        left = self.cooling()
        state = "cooldown" if left else ("error" if self.errors_in_row else ("ok" if self.uses else "idle"))
        return {"state": state, "cooldown_left": int(left), "uses": self.uses, "failures": self.failures,
                "last_used": self.last_used, "last_error": self.last_error}


HEALTH: dict[str, KeyHealth] = {}   # por id de entrada; sobrevive a recargar la configuración


def health(entry_id: str) -> KeyHealth:
    return HEALTH.setdefault(entry_id, KeyHealth())


def _status_code(exc: BaseException) -> int | None:
    code = getattr(exc, "status_code", None)
    if code is None:
        code = getattr(getattr(exc, "response", None), "status_code", None)
    return code if isinstance(code, int) else None


def _retry_after(exc: BaseException) -> float | None:
    headers = getattr(getattr(exc, "response", None), "headers", None)
    try:
        return float(headers.get("retry-after")) if headers and headers.get("retry-after") else None
    except (TypeError, ValueError):
        return None


def classify(exc: BaseException) -> tuple[str, float] | None:
    """(motivo, segundos de descanso) si conviene probar con otra key; None si es un error de la petición."""
    code = _status_code(exc)
    name = type(exc).__name__
    msg = str(exc).lower()
    if code == 429:
        if any(w in msg for w in ("quota", "credit", "billing", "insufficient")):
            return "Sin saldo o cuota agotada", 1800
        return "Límite de uso alcanzado", min(max(_retry_after(exc) or 60, 5), 900)
    if code in (401, 403):
        return "Key no válida o sin permiso", 1800
    if code == 402:
        return "Sin saldo", 1800
    if code is not None and code >= 500:
        return "El proveedor está fallando", 30
    if "Connection" in name or "Timeout" in name:
        return "Sin conexión con el proveedor", 30
    if any(w in msg for w in ("insufficient_quota", "insufficient balance", "credit balance")):
        return "Sin saldo o cuota agotada", 1800
    return None


# ----------------------------------------------------------------------------- proveedor con pool
@dataclass
class Member:
    entry: dict
    provider: VisionProvider


@dataclass
class PooledProvider:
    """Se comporta como un proveedor normal; por dentro elige la key de cada petición."""
    members: list[Member]
    auto: bool = True
    _turn: Any = field(default=None, repr=False)
    _current: int = 0

    def __post_init__(self) -> None:
        if not self.members:
            raise PoolError("El pool no tiene ninguna key activa")
        self._turn = itertools.count()

    # Lo que muestran el panel y los costes: la key que se usó la última vez
    @property
    def current(self) -> Member:
        return self.members[min(self._current, len(self.members) - 1)]

    @property
    def model(self) -> str:
        return self.current.provider.model

    @property
    def label(self) -> str:
        return self.current.provider.label

    @property
    def local(self) -> bool:
        return getattr(self.current.provider, "local", False)

    @property
    def size(self) -> int:
        return len(self.members)

    def _order(self) -> list[int]:
        n = len(self.members)
        if not self.auto:
            return [0]
        start = next(self._turn) % n
        ring = [(start + i) % n for i in range(n)]
        now = time.time()
        ready = [i for i in ring if not health(self.members[i].entry["id"]).cooling(now)]
        resting = sorted((i for i in ring if i not in ready),
                         key=lambda i: health(self.members[i].entry["id"]).cooldown_until)
        return ready + resting

    async def generate(self, system: str, user_text: str, frame_b64: str | None) -> AIResult:
        last_exc: BaseException | None = None
        for i in self._order():
            m = self.members[i]
            h = health(m.entry["id"])
            try:
                result = await m.provider.generate(system, user_text, frame_b64)
            except Exception as exc:  # noqa: BLE001 - se clasifica abajo
                reason = classify(exc)
                h.failures += 1
                h.errors_in_row += 1
                h.last_error = reason[0] if reason else type(exc).__name__
                if reason is None or not self.auto:
                    raise
                h.cooldown_until = time.time() + reason[1]
                log.warning("Pool: la key %s (%s) falló: %s. Pruebo con la siguiente.",
                            mask(m.entry.get("key", "")), m.provider.label, reason[0])
                last_exc = exc
                continue
            h.uses += 1
            h.errors_in_row = 0
            h.last_error = ""
            h.last_used = time.time()
            self._current = i
            return result
        raise RuntimeError("Ninguna key del pool funciona ahora mismo. "
                           "Revisa el gestor de APIs o añade otra key.") from last_exc


def build(s: Settings, entries: list[dict], auto: bool,
          factory: Callable[[Settings], VisionProvider] = build_provider) -> PooledProvider | None:
    """Proveedor con todas las keys activas, o None si el pool está vacío."""
    members = []
    for e in entries:
        if not e.get("enabled", True):
            continue
        es = entry_settings(s, e)
        if es.missing_ai():
            log.warning("Pool: la key %s está incompleta (%s); se omite", mask(e.get("key", "")),
                        ", ".join(es.missing_ai()))
            continue
        try:
            members.append(Member(e, factory(es)))
        except Exception as exc:  # noqa: BLE001
            log.error("Pool: no se pudo preparar la key %s: %s", mask(e.get("key", "")), exc)
    return PooledProvider(members, auto) if members else None


def public(entries: list[dict], auto: bool, current_id: str | None = None) -> dict:
    out = []
    for i, e in enumerate(entries):
        preset = PRESETS.get(e["provider"])
        label = "Anthropic (Claude)" if e["provider"] == "anthropic" else (preset.label if preset else e["provider"])
        out.append({"id": e["id"], "provider": e["provider"], "provider_label": label, "label": e.get("label", ""),
                    "model": e.get("model", ""), "base_url": e.get("base_url", ""), "enabled": e.get("enabled", True),
                    "primary": i == next((j for j, x in enumerate(entries) if x.get("enabled", True)), -1),
                    "current": e["id"] == current_id, "key": mask(e.get("key", "")),
                    "added_at": e.get("added_at", 0), "health": health(e["id"]).public()})
    return {"auto": auto, "entries": out, "active": sum(1 for e in entries if e.get("enabled", True))}
