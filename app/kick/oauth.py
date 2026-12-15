"""OAuth 2.1 + PKCE contra id.kick.com (según docs.kick.com)."""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx

from ..config import Settings


class KickAuthError(RuntimeError):
    pass


def make_pkce_pair() -> tuple[str, str]:
    """Devuelve (code_verifier, code_challenge S256) según RFC 7636."""
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


@dataclass
class PendingLogin:
    verifier: str
    created_at: float = field(default_factory=time.time)
    meta: dict = field(default_factory=dict)


class PendingLogins:
    """Guarda state -> code_verifier en memoria (caduca a los 10 min, un solo uso)."""

    TTL, MAX = 600, 1000

    def __init__(self) -> None:
        self._items: dict[str, PendingLogin] = {}

    def add(self, state: str, verifier: str, **meta) -> None:
        self._purge()
        while len(self._items) >= self.MAX:  # en la web cualquiera puede abrir la página de entrada
            del self._items[next(iter(self._items))]
        self._items[state] = PendingLogin(verifier, meta=meta)

    def take(self, state: str) -> PendingLogin | None:
        self._purge()
        return self._items.pop(state, None)

    def pop(self, state: str) -> str | None:
        item = self.take(state)
        return item.verifier if item else None

    def _purge(self) -> None:
        now = time.time()
        for k in [k for k, v in self._items.items() if now - v.created_at > self.TTL]:
            del self._items[k]


def build_authorize_url(s: Settings, state: str, challenge: str, scope: str = "") -> str:
    params = {
        "response_type": "code",
        "client_id": s.kick_client_id,
        "redirect_uri": s.kick_redirect_uri,
        "scope": scope or s.kick_scopes,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    return f"{s.kick_oauth_base}/oauth/authorize?{urlencode(params)}"


def _normalize_token(data: dict) -> dict:
    if "access_token" not in data:
        raise KickAuthError(f"Respuesta de token inesperada: claves={list(data)}")
    expires_in = int(float(data.get("expires_in") or 3600))  # la doc no fija el tipo
    return {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token", ""),
        "scope": data.get("scope", ""),
        "token_type": data.get("token_type", "Bearer"),
        "expires_at": time.time() + expires_in,
        "updated_at": time.time(),  # para saber qué token es más reciente al sincronizar PCs
    }


async def _post_token(s: Settings, http: httpx.AsyncClient, form: dict) -> dict:
    resp = await http.post(
        f"{s.kick_oauth_base}/oauth/token",
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=20,
    )
    if resp.status_code != 200:
        raise KickAuthError(f"Token endpoint devolvió {resp.status_code}: {resp.text[:200]}")
    return _normalize_token(resp.json())


async def exchange_code(s: Settings, http: httpx.AsyncClient, code: str, verifier: str) -> dict:
    return await _post_token(
        s,
        http,
        {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": s.kick_client_id,
            "client_secret": s.kick_client_secret.get_secret_value(),
            "redirect_uri": s.kick_redirect_uri,
            "code_verifier": verifier,
        },
    )


async def refresh_token(s: Settings, http: httpx.AsyncClient, refresh: str) -> dict:
    if not refresh:
        raise KickAuthError("No hay refresh_token; vuelve a conectar la cuenta")
    tok = await _post_token(
        s,
        http,
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": s.kick_client_id,
            "client_secret": s.kick_client_secret.get_secret_value(),
        },
    )
    # Si Kick no rota el refresh token, conservamos el anterior.
    tok["refresh_token"] = tok["refresh_token"] or refresh
    return tok


async def revoke(s: Settings, http: httpx.AsyncClient, token: str, hint: str) -> None:
    # La doc define token/token_hint_type como parámetros de query.
    await http.post(
        f"{s.kick_oauth_base}/oauth/revoke",
        params={"token": token, "token_hint_type": hint},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=15,
    )
