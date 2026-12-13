"""Credenciales de las apps de Kick y Google integradas en el .exe oficial.

Kick exige Client ID + Client Secret para iniciar sesión y renovar el token
(https://docs.kick.com/getting-started/generating-tokens-oauth2-flow). Para que nadie
tenga que crear su propia app, el dueño del proyecto crea UNA app de Kick y el build
oficial (GitHub Actions, secretos KICK_CLIENT_ID / KICK_CLIENT_SECRET) genera
`app/_kick_builtin.py` justo antes de empaquetar. Ese archivo nunca se sube al repo.

El secreto va ofuscado (XOR), no cifrado: evita que salga con un simple `strings`,
pero alguien con experiencia podría extraerlo del .exe. Si eso pasa, se regenera el
secreto en kick.com/settings/developer y se publica una versión nueva.

Google (login para sincronizar entre PCs) usa un cliente "Desktop app": su propia
documentación dice que ese client_secret no es confidencial, así que integrarlo es lo previsto.
"""
from __future__ import annotations

def _unx(x: bytes, pad: bytes) -> str:
    return bytes(a ^ b for a, b in zip(x, pad)).decode("utf-8")


try:
    from . import _kick_builtin as _gen  # type: ignore[attr-defined]

    CLIENT_ID = _gen.CLIENT_ID
    CLIENT_SECRET = _unx(_gen.SECRET_X, _gen.PAD)
    GOOGLE_CLIENT_ID = getattr(_gen, "GOOGLE_CLIENT_ID", "")
    GOOGLE_CLIENT_SECRET = _unx(getattr(_gen, "GOOGLE_SECRET_X", b""), getattr(_gen, "GOOGLE_PAD", b""))
except ImportError:  # copia de desarrollo: se usan las variables del .env
    CLIENT_ID = CLIENT_SECRET = GOOGLE_CLIENT_ID = GOOGLE_CLIENT_SECRET = ""


def _x(value: str) -> tuple[bytes, bytes]:
    import secrets

    raw = value.encode("utf-8")
    pad = secrets.token_bytes(len(raw))
    return bytes(a ^ b for a, b in zip(raw, pad)), pad


def render_module(client_id: str, client_secret: str, google_id: str = "", google_secret: str = "") -> str:
    """Código de `app/_kick_builtin.py` (lo usa scripts/build_exe.py)."""
    sx, pad = _x(client_secret)
    gx, gpad = _x(google_secret)
    return (
        "# Generado por scripts/build_exe.py. NO subir a git.\n"
        f"CLIENT_ID = {client_id!r}\n"
        f"PAD = {pad!r}\n"
        f"SECRET_X = {sx!r}\n"
        f"GOOGLE_CLIENT_ID = {google_id!r}\n"
        f"GOOGLE_PAD = {gpad!r}\n"
        f"GOOGLE_SECRET_X = {gx!r}\n"
    )
