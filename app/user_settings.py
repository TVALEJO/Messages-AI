"""Ajustes que el usuario elige en el panel (proveedor de IA, key, modelo, transcripción).

Se guardan en data/user_settings.json; las keys van cifradas con la clave local
(data/secret.key). Tienen prioridad sobre el .env, que queda solo para usuarios avanzados.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .crypto import TokenCipher

FILE_NAME = "user_settings.json"
PLAIN_FIELDS = ("ai_provider", "ai_model", "ai_base_url", "transcriber", "transcribe_model", "transcribe_base_url")
SECRET_FIELDS = ("ai_api_key", "transcribe_api_key", "ai_pool")  # ai_pool: lista de keys del pool
# Ajustes de actualización elegidos en «Ajustes» (no son texto: se guardan con su tipo)
TYPED_FIELDS = {"update_mode": str, "update_beta": bool, "update_interval_hours": (int, float),
                "ai_pool_auto": bool}


def path(data_dir: Path) -> Path:
    return data_dir / FILE_NAME


def load(data_dir: Path, key: str) -> dict[str, Any]:
    p = path(data_dir)
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, Any] = {k: raw[k] for k in PLAIN_FIELDS if k in raw and isinstance(raw[k], str)}
    out.update({k: raw[k] for k, t in TYPED_FIELDS.items() if k in raw and isinstance(raw[k], t)})
    enc = raw.get("secrets")
    if enc:
        try:
            for k, v in TokenCipher(key).decrypt_json(enc.encode()).items():
                if k in SECRET_FIELDS and v:
                    out[k] = v
        except ValueError:
            pass  # la clave local cambió: hay que volver a escribir la key en el panel
    return out


def replace(data_dir: Path, key: str, values: dict[str, Any]) -> None:
    """Como save, pero lo que no viene en `values` se borra (p. ej. la última key del pool)."""
    _write(data_dir, key, {}, values)


def save(data_dir: Path, key: str, values: dict[str, Any]) -> None:
    """Actualiza solo las claves que vienen en `values` y conserva el resto."""
    _write(data_dir, key, load(data_dir, key), values)


def _write(data_dir: Path, key: str, current: dict[str, Any], values: dict[str, Any]) -> None:
    for k, v in values.items():
        if k in PLAIN_FIELDS or k in SECRET_FIELDS or k in TYPED_FIELDS:
            current[k] = v
    plain: dict[str, Any] = {k: current.get(k) or "" for k in PLAIN_FIELDS if k in current}
    plain.update({k: current[k] for k, t in TYPED_FIELDS.items() if k in current and isinstance(current[k], t)})
    secret = {k: current[k] for k in SECRET_FIELDS if current.get(k)}
    if secret:
        plain["secrets"] = TokenCipher(key).encrypt_json(secret).decode()
    p = path(data_dir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(plain, indent=2), encoding="utf-8")
    os.replace(tmp, p)
