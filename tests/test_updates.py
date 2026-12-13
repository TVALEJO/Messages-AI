import asyncio
import time

import httpx
import respx

from app.updates import UpdateChecker, is_newer, parse_version

API = "https://api.github.com/repos/TVALEJO/messages-ai/releases/latest"


def _check(checker, force=False):
    async def go():
        async with httpx.AsyncClient() as http:
            return await checker.check(http, force=force)
    return asyncio.run(go())


def test_version_compare():
    assert parse_version("v1.2.3") == (1, 2, 3) and parse_version("1.4") == (1, 4, 0)
    assert is_newer("v1.10.0", "1.9.9") and not is_newer("v1.1.0", "1.1.0")
    assert not is_newer("basura", "1.0.0")


@respx.mock
def test_new_release_detected_and_cached(tmp_path):
    route = respx.get(API).mock(return_value=httpx.Response(
        200, headers={"ETag": 'W/"abc"'},
        json={"tag_name": "v9.0.0", "html_url": "https://github.com/TVALEJO/messages-ai/releases/tag/v9.0.0"}))
    c = UpdateChecker("TVALEJO/messages-ai", tmp_path / "u.json", current="1.1.0")
    info = _check(c)
    assert info.available and info.latest == "v9.0.0"
    assert route.calls.last.request.headers["X-GitHub-Api-Version"] == "2022-11-28"
    # Dentro de las 24 h no vuelve a consultar
    _check(c)
    assert route.call_count == 1
    # Tras reiniciar el programa, la cache se recupera
    c2 = UpdateChecker("TVALEJO/messages-ai", tmp_path / "u.json", current="1.1.0")
    assert c2.info.available and c2.info.etag == 'W/"abc"'


@respx.mock
def test_conditional_request_304(tmp_path):
    cache = tmp_path / "u.json"
    cache.write_text('{"latest": "v1.0.0", "url": "u", "checked_at": %d, "etag": "W/\\"e1\\""}' % (time.time() - 90000))
    route = respx.get(API).mock(return_value=httpx.Response(304))
    c = UpdateChecker("TVALEJO/messages-ai", cache, current="1.1.0")
    info = _check(c)
    assert route.calls.last.request.headers["If-None-Match"] == 'W/"e1"'
    assert not info.available and time.time() - info.checked_at < 5


@respx.mock
def test_offline_and_disabled_never_fail(tmp_path):
    respx.get(API).mock(side_effect=httpx.ConnectError("sin red"))
    c = UpdateChecker("TVALEJO/messages-ai", tmp_path / "u.json", current="1.1.0")
    assert not _check(c).available
    off = UpdateChecker("TVALEJO/messages-ai", tmp_path / "v.json", enabled=False)
    assert _check(off, force=True).latest == ""
