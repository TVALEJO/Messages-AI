"""Chat del canal en vivo, por los webhooks oficiales de Kick (evento chat.message.sent).

Solo en la versión web: Kick necesita una dirección pública a la que enviar los mensajes, y hay que
ponerla una vez en la app de Kick (kick.com/settings/developer). Los mensajes solo están en memoria.
https://docs.kick.com/events/webhook-security
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from ..config import Settings

log = logging.getLogger(__name__)
EVENT = "chat.message.sent"
RETRY_S, RECHECK_S = 300, 3600
MAX_AGE_S = 600       # avisos más viejos que esto no se aceptan
_EMOTE = re.compile(r"\[emote:\d+:([^\]\s]*)\]")


class ChatFeed:
    def __init__(self, s: Settings, http: httpx.AsyncClient) -> None:
        self._s, self._http = s, http
        self._api = f"{s.kick_api_base}/public/v1"
        self._path: Path = s.data_dir / "chat.json"  # canales a los que nos hemos suscrito
        try:
            self._mine: set[int] = set(json.loads(self._path.read_text()))
        except (OSError, ValueError):
            self._mine = set()
        self._msgs: dict[int, deque] = {}
        self._next: dict[int, float] = {}
        self._ids: deque[str] = deque(maxlen=3000)
        self._idset: set[str] = set()
        self._token, self._token_until = "", 0.0
        self._key, self._key_at = None, 0.0
        self._lock = asyncio.Lock()
        self.error, self.last = "", 0.0

    # ---------------- suscripciones (con el permiso de la app) ----------------
    async def _call(self, method: str, **kw) -> dict:
        if time.time() > self._token_until:
            r = await self._http.post("https://id.kick.com/oauth/token", timeout=20, data={
                "grant_type": "client_credentials", "client_id": self._s.kick_client_id,
                "client_secret": self._s.kick_client_secret.get_secret_value()})
            r.raise_for_status()
            tok = r.json()
            self._token, self._token_until = tok["access_token"], time.time() + float(tok.get("expires_in") or 3600) - 120
        r = await self._http.request(method, f"{self._api}/events/subscriptions", timeout=20,
                                     headers={"Authorization": f"Bearer {self._token}"}, **kw)
        if r.status_code == 401:
            self._token_until = 0
        r.raise_for_status()
        return r.json() if r.content else {}

    async def _list(self, channel: int) -> list[str]:
        rows = (await self._call("GET", params={"broadcaster_user_id": channel})).get("data") or []
        return [x["id"] for x in rows if x.get("event") == EVENT and x.get("broadcaster_user_id") == channel]

    async def ensure(self, channel: int) -> None:
        """Pide a Kick el chat de este canal. Si falla, se comenta igual, solo que sin leer el chat."""
        self._msgs.setdefault(channel, deque(maxlen=60))
        async with self._lock:
            if time.time() < self._next.get(channel, 0):
                return
            self._next[channel] = time.time() + RETRY_S
            try:
                if not await self._list(channel):
                    res = await self._call("POST", json={"broadcaster_user_id": channel, "method": "webhook",
                                                         "events": [{"name": EVENT, "version": 1}]})
                    bad = next((x["error"] for x in res.get("data") or [] if x.get("error")), "")
                    if bad:
                        raise ValueError(bad)
                self._remember(self._mine | {channel})
                self._next[channel] = time.time() + RECHECK_S
                self.error = ""
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                self.error = f"Kick no dio el chat: {str(exc)[:160]}"
                log.warning("[chat %s] %s", channel, self.error)

    async def release(self, active: set[int]) -> None:
        """Deja de recibir los canales donde ya no comenta ninguna cuenta."""
        async with self._lock:
            for ch in [c for c in self._mine if c not in active]:
                try:
                    ids = await self._list(ch)
                    if ids:
                        await self._call("DELETE", params=[("id", i) for i in ids])
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                    log.warning("[chat %s] no se pudo dejar de recibir: %s", ch, exc)
                    continue
                self._remember(self._mine - {ch})
                self._msgs.pop(ch, None)
                self._next.pop(ch, None)

    def _remember(self, mine: set[int]) -> None:
        self._mine = mine
        self._path.write_text(json.dumps(sorted(mine)))

    # ---------------- recepción ----------------
    async def _public_key(self, fresh: bool = False):
        # La clave puede cambiar: si una firma no cuadra se pide otra vez, como mucho cada 10 minutos
        if self._key is None and time.time() - self._key_at < 30:
            raise ValueError("todavía sin clave pública")
        if self._key is None or (fresh and time.time() - self._key_at > 600):
            self._key_at = time.time()
            r = await self._http.get(f"{self._api}/public-key", timeout=15)
            r.raise_for_status()
            self._key = serialization.load_pem_public_key(r.json()["data"]["public_key"].encode())
        return self._key

    async def receive(self, headers, body: bytes) -> bool:
        """Procesa un aviso. False si no viene de Kick."""
        mid, ts = headers.get("kick-event-message-id", ""), headers.get("kick-event-message-timestamp", "")
        try:
            sig = base64.b64decode(headers.get("kick-event-signature", ""), validate=True)
            at = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            age = abs((datetime.now(timezone.utc) - at).total_seconds())
        except (ValueError, TypeError):
            return False
        if not mid or not sig or age > MAX_AGE_S:
            return False
        signed = f"{mid}.{ts}.".encode() + body
        for fresh in (False, True):
            try:
                (await self._public_key(fresh)).verify(sig, signed, padding.PKCS1v15(), hashes.SHA256())
                break
            except InvalidSignature:
                if fresh:
                    return False
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                log.warning("No se pudo leer la clave pública de Kick: %s", exc)
                return False
        if mid in self._idset or headers.get("kick-event-type") != EVENT:
            return True
        if len(self._ids) == self._ids.maxlen:
            self._idset.discard(self._ids[0])
        self._ids.append(mid)
        self._idset.add(mid)
        try:
            d = json.loads(body)
            box = self._msgs.get(int(d["broadcaster"]["user_id"]))
            self.last = time.time()
            text = " ".join(_EMOTE.sub(r"\1", str(d["content"])).split())[:200]
            who = d["sender"]
            if box is not None and text:
                box.append((time.time(), int(who.get("user_id") or 0), text))
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        return True

    def public(self) -> dict:
        return {"url": f"{self._s.public_url}/kick/eventos", "channels": len(self._mine), "last": self.last,
                "error": self.error}

    def recent(self, channel: int, skip: set[int], limit: int = 15, max_age: float = 180) -> list[str]:
        """Los últimos mensajes de otras personas (sin nombres ni los de tus propias cuentas)."""
        now = time.time()
        return [text for at, uid, text in self._msgs.get(channel, ())
                if now - at < max_age and uid not in skip][-limit:]
