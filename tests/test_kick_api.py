import asyncio
import json
import time

import httpx
import pytest
import respx

from app.crypto import TokenCipher
from app.db import Database
from app.kick.api import KickAPIError, KickClient, TokenManager


def _setup(settings, expires_in=3600):
    db = Database(settings.db_path)
    cipher = TokenCipher(settings.token_encryption_key.get_secret_value())
    tok = {"access_token": "OLD", "refresh_token": "R1", "expires_at": time.time() + expires_in}
    acc = db.upsert_account(42, "tester", cipher.encrypt_json(tok))
    return db, cipher, acc


def _run(settings, db, cipher, fn):
    async def go():
        async with httpx.AsyncClient() as http:
            return await fn(KickClient(settings, http, TokenManager(settings, db, cipher, http)))
    return asyncio.run(go())


@respx.mock
def test_send_chat_payload(settings):
    db, cipher, acc = _setup(settings)
    route = respx.post("https://api.kick.com/public/v1/chat").mock(
        return_value=httpx.Response(200, json={"data": {"is_sent": True, "message_id": "m1"}, "message": "OK"})
    )
    assert _run(settings, db, cipher, lambda k: k.send_chat(acc, 999, "hola")) == "m1"
    req = route.calls.last.request
    assert json.loads(req.content) == {"content": "hola", "type": "user", "broadcaster_user_id": 999}
    assert req.headers["Authorization"] == "Bearer OLD"


@respx.mock
def test_expired_token_is_refreshed_and_reencrypted(settings):
    db, cipher, acc = _setup(settings, expires_in=10)
    token_route = respx.post("https://id.kick.com/oauth/token").mock(
        return_value=httpx.Response(200, json={"access_token": "NEW", "refresh_token": "R2",
                                               "expires_in": 7200, "scope": "chat:write", "token_type": "Bearer"})
    )
    ch_route = respx.get("https://api.kick.com/public/v1/channels").mock(
        return_value=httpx.Response(200, json={"data": [{
            "broadcaster_user_id": 7, "slug": "abc", "stream_title": "t",
            "category": {"id": 1, "name": "Minecraft", "thumbnail": ""},
            "stream": {"is_live": True}}], "message": "OK"})
    )
    ch = _run(settings, db, cipher, lambda k: k.get_channel(acc, "abc"))
    assert ch.broadcaster_user_id == 7 and ch.is_live and ch.category == "Minecraft"
    assert ch_route.calls.last.request.url.params["slug"] == "abc"
    form = dict(x.split("=") for x in token_route.calls.last.request.content.decode().split("&"))
    assert form["grant_type"] == "refresh_token" and form["refresh_token"] == "R1"
    stored = cipher.decrypt_json(db.get_token_blob(acc))
    assert stored["access_token"] == "NEW" and stored["refresh_token"] == "R2"


@respx.mock
def test_401_forces_refresh_then_retries(settings):
    db, cipher, acc = _setup(settings)
    respx.post("https://id.kick.com/oauth/token").mock(
        return_value=httpx.Response(200, json={"access_token": "NEW", "expires_in": 3600})
    )
    route = respx.post("https://api.kick.com/public/v1/chat").mock(side_effect=[
        httpx.Response(401, json={"message": "Unauthorized", "data": None}),
        httpx.Response(200, json={"data": {"is_sent": True, "message_id": "m2"}, "message": "OK"}),
    ])
    assert _run(settings, db, cipher, lambda k: k.send_chat(acc, 1, "x")) == "m2"
    assert route.calls[1].request.headers["Authorization"] == "Bearer NEW"
    # refresh token no rotado => se conserva el anterior
    assert cipher.decrypt_json(db.get_token_blob(acc))["refresh_token"] == "R1"


@respx.mock
def test_429_raises_with_retry_after(settings):
    db, cipher, acc = _setup(settings)
    respx.post("https://api.kick.com/public/v1/chat").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "30"}, json={"message": "Too Many Requests"})
    )
    with pytest.raises(KickAPIError) as ei:
        _run(settings, db, cipher, lambda k: k.send_chat(acc, 1, "x"))
    assert ei.value.status == 429 and ei.value.retry_after == 30


@respx.mock
def test_channel_with_underscore_is_found_by_its_hyphen_slug(settings):
    db, cipher, acc = _setup(settings)

    def reply(request):
        found = request.url.params["slug"] == "las-valijas"
        return httpx.Response(200, json={"data": [{"broadcaster_user_id": 7, "slug": "las-valijas"}] if found else []})

    respx.get("https://api.kick.com/public/v1/channels").mock(side_effect=reply)
    assert _run(settings, db, cipher, lambda k: k.get_channel(acc, "las_valijas")).slug == "las-valijas"
    with pytest.raises(KickAPIError, match="no_existe|no-existe"):
        _run(settings, db, cipher, lambda k: k.get_channel(acc, "no_existe"))


@pytest.mark.parametrize("text", ["https://kick.com/las-valijas", "kick.com/Las-Valijas/", "@las-valijas",
                                  "https://www.kick.com/las-valijas/videos?x=1", " LAS-VALIJAS "])
def test_channel_accepts_url_or_name(text):
    from app.models import SessionConfig
    assert SessionConfig(channel_slug=text).channel_slug == "las-valijas"
