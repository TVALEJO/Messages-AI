"""Cliente de la API pública de Kick + gestor de tokens con auto-refresh."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from ..config import Settings
from ..crypto import TokenCipher
from ..db import Database
from . import oauth

log = logging.getLogger(__name__)

REFRESH_MARGIN_S = 300  # refresca si caduca en menos de 5 min


class KickAPIError(RuntimeError):
    def __init__(self, status: int, message: str, retry_after: float | None = None) -> None:
        super().__init__(f"Kick API {status}: {message}")
        self.status = status
        self.retry_after = retry_after


@dataclass
class ChannelInfo:
    broadcaster_user_id: int
    slug: str
    is_live: bool
    category: str
    stream_title: str


class TokenManager:
    """Descifra, refresca y vuelve a cifrar los tokens de cada cuenta (un lock por cuenta)."""

    def __init__(self, s: Settings, db: Database, cipher: TokenCipher, http: httpx.AsyncClient) -> None:
        self._s, self._db, self._cipher, self._http = s, db, cipher, http
        self._locks: dict[int, asyncio.Lock] = {}

    async def access_token(self, account_id: int, force_refresh: bool = False) -> str:
        lock = self._locks.setdefault(account_id, asyncio.Lock())
        async with lock:
            blob = self._db.get_token_blob(account_id)
            if blob is None:
                raise oauth.KickAuthError(f"Cuenta {account_id} no existe")
            try:
                tok = self._cipher.decrypt_json(blob)
            except ValueError as exc:
                raise oauth.KickAuthError(str(exc)) from exc
            if not tok.get("access_token"):
                raise oauth.KickAuthError("Sesión cerrada: pulsa «Volver a entrar» para reconectar esta cuenta")
            if force_refresh or tok["expires_at"] - time.time() < REFRESH_MARGIN_S:
                log.info("Refrescando token de la cuenta %s", account_id)
                tok = await oauth.refresh_token(self._s, self._http, tok.get("refresh_token", ""))
                self._db.set_token_blob(account_id, self._cipher.encrypt_json(tok))
            return tok["access_token"]

    def stored_token(self, account_id: int) -> dict | None:
        blob = self._db.get_token_blob(account_id)
        return self._cipher.decrypt_json(blob) if blob else None

    def logged_in(self, account_id: int) -> bool:
        try:
            tok = self.stored_token(account_id)
        except ValueError:
            return False
        return bool(tok and tok.get("access_token"))

    def clear(self, account_id: int) -> None:
        """Cierra la sesión: borra el token pero conserva la cuenta y su configuración."""
        self._db.set_token_blob(account_id, self._cipher.encrypt_json({"updated_at": time.time()}))


class KickClient:
    def __init__(self, s: Settings, http: httpx.AsyncClient, tokens: TokenManager) -> None:
        self._base = f"{s.kick_api_base}/public/v1"
        self._http = http
        self._tokens = tokens

    async def _request(self, account_id: int, method: str, path: str, **kw: Any) -> dict:
        for attempt in (1, 2):
            token = await self._tokens.access_token(account_id, force_refresh=attempt == 2)
            resp = await self._http.request(
                method,
                f"{self._base}{path}",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=20,
                **kw,
            )
            if resp.status_code == 401 and attempt == 1:
                log.warning("401 de Kick; forzando refresh del token (cuenta %s)", account_id)
                continue
            if resp.status_code >= 400:
                msg = _error_message(resp)
                retry_after = _float_or_none(resp.headers.get("Retry-After"))
                raise KickAPIError(resp.status_code, msg, retry_after)
            return resp.json() if resp.content else {}
        raise KickAPIError(401, "No autorizado tras refrescar el token")

    @staticmethod
    async def me_with_token(s: Settings, http: httpx.AsyncClient, access_token: str) -> tuple[int, str]:
        """GET /users sin ids => usuario autenticado. Se usa justo tras el login."""
        resp = await http.get(
            f"{s.kick_api_base}/public/v1/users",
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            timeout=20,
        )
        if resp.status_code != 200:
            raise KickAPIError(resp.status_code, _error_message(resp))
        data = resp.json().get("data") or []
        if not data:
            raise KickAPIError(500, "GET /users no devolvió el usuario")
        return int(data[0]["user_id"]), str(data[0]["name"])

    async def get_channel(self, account_id: int, slug: str) -> ChannelInfo:
        # El nombre puede llevar "_" y la URL del canal "-" (las_valijas -> kick.com/las-valijas)
        data: list = []
        for candidate in dict.fromkeys((slug, slug.replace("_", "-"))):
            body = await self._request(account_id, "GET", "/channels", params={"slug": candidate})
            data = body.get("data") or []
            if data:
                slug = candidate
                break
        if not data:
            raise KickAPIError(404, f"Canal '{slug}' no encontrado. Copia la URL del canal desde Kick y pégala en «Canal»")
        ch = data[0]
        stream = ch.get("stream") or {}
        return ChannelInfo(
            broadcaster_user_id=int(ch["broadcaster_user_id"]),
            slug=ch.get("slug") or slug,
            is_live=bool(stream.get("is_live")),
            category=(ch.get("category") or {}).get("name", ""),
            stream_title=ch.get("stream_title", ""),
        )

    async def send_chat(self, account_id: int, broadcaster_user_id: int, content: str) -> str:
        body = await self._request(
            account_id,
            "POST",
            "/chat",
            json={"content": content, "type": "user", "broadcaster_user_id": broadcaster_user_id},
        )
        data = body.get("data") or {}
        if not data.get("is_sent"):
            raise KickAPIError(200, f"Kick no envió el mensaje: {body.get('message', '')}")
        return str(data.get("message_id", ""))


def _error_message(resp: httpx.Response) -> str:
    try:
        j = resp.json()
        return str(j.get("message") or j.get("error") or j)[:300]
    except ValueError:
        return resp.text[:300]


def _float_or_none(v: str | None) -> float | None:
    try:
        return float(v) if v else None
    except ValueError:
        return None
