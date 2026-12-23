"""Copia de seguridad en un archivo cifrado con una contraseña que solo sabe el usuario."""
from __future__ import annotations

import base64
import hashlib
import json
import os

from cryptography.fernet import Fernet, InvalidToken

FORMAT = "messages-ai-backup"
MIN_PASSWORD = 8


def _key(password: str, salt: bytes) -> Fernet:
    raw = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 15, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024)
    return Fernet(base64.urlsafe_b64encode(raw))


def pack(data: dict, password: str) -> bytes:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"La contraseña de la copia debe tener al menos {MIN_PASSWORD} caracteres")
    salt = os.urandom(16)
    return json.dumps({"format": FORMAT, "version": 1, "salt": base64.b64encode(salt).decode(),
                       "data": _key(password, salt).encrypt(json.dumps(data).encode("utf-8")).decode()}).encode()


def unpack(raw: str, password: str) -> dict:
    try:
        d = json.loads(raw)
        if d["format"] != FORMAT or d["version"] != 1:
            raise ValueError
        salt, blob = base64.b64decode(d["salt"]), d["data"].encode()
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("Ese archivo no es una copia de Messages AI") from None
    try:
        return json.loads(_key(password, salt).decrypt(blob))
    except InvalidToken:
        raise ValueError("La contraseña no es la de esta copia, o el archivo está dañado") from None
