"""Cifrado simétrico (Fernet / AES-128-CBC + HMAC) para tokens guardados en disco."""
from __future__ import annotations

import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class TokenCipher:
    def __init__(self, key: str) -> None:
        if not key:
            raise ValueError("TOKEN_ENCRYPTION_KEY vacía. Genera una con: python -m scripts.gen_key")
        try:
            self._f = Fernet(key.encode())
        except (ValueError, TypeError) as exc:
            raise ValueError("TOKEN_ENCRYPTION_KEY no es una clave Fernet válida") from exc

    def encrypt_json(self, data: dict[str, Any]) -> bytes:
        return self._f.encrypt(json.dumps(data).encode("utf-8"))

    def decrypt_json(self, blob: bytes) -> dict[str, Any]:
        try:
            return json.loads(self._f.decrypt(blob).decode("utf-8"))
        except InvalidToken as exc:
            raise ValueError(
                "No se pudo descifrar el token: ¿cambiaste TOKEN_ENCRYPTION_KEY? "
                "Vuelve a conectar la cuenta."
            ) from exc
