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
SECRET_FIELDS = ("ai_api_key", "transcribe_api_key")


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
    enc = raw.get("secrets")
    if enc:
        try:
            for k, v in TokenCipher(key).decrypt_json(enc.encode()).items():
                if k in SECRET_FIELDS and v:
                    out[k] = v
        except ValueError:
            pass  # la clave local cambió: hay que volver a escribir la key en el panel
    return out


def save(data_dir: Path, key: str, values: dict[str, Any]) -> None:
    plain: dict[str, Any] = {k: values.get(k) or "" for k in PLAIN_FIELDS if k in values}
    secret = {k: values[k] for k in SECRET_FIELDS if values.get(k)}
    if secret:
        plain["secrets"] = TokenCipher(key).encrypt_json(secret).decode()
    p = path(data_dir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(plain, indent=2), encoding="utf-8")
    os.replace(tmp, p)
