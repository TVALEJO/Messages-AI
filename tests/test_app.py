from fastapi.testclient import TestClient

from app.db import Database
from app.main import create_app


def _client(settings):
    return TestClient(create_app(settings), base_url=f"http://localhost:{settings.port}")


def test_local_only_and_csrf(settings):
    with _client(settings) as c:
        assert c.get("/").status_code == 200
        assert c.get("/api/status").status_code == 200
        assert c.get("/api/status", headers={"host": "evil.com"}).status_code == 403
        assert c.post("/api/panic").status_code == 403                       # sin X-KC
        assert c.post("/api/panic", headers={"X-KC": "1", "Origin": "https://evil.com"}).status_code == 403
        assert c.post("/api/panic", headers={"X-KC": "1"}).status_code == 200
        assert c.get("/api/status").json()["panic"] is True


def test_login_redirects_to_kick_with_pkce(settings):
    with _client(settings) as c:
        r = c.get("/login", follow_redirects=False)
        assert r.status_code in (302, 307)
        loc = r.headers["location"]
        assert loc.startswith("https://id.kick.com/oauth/authorize?") and "code_challenge=" in loc
        assert c.get("/callback?code=x&state=unknown").status_code == 400


def test_config_endpoint_validation(settings):
    with _client(settings) as c:
        acc = Database(settings.db_path).upsert_account(42, "tester", b"x")
        h = {"X-KC": "1"}
        assert c.put(f"/api/accounts/{acc}/config", json={"channel_slug": "x y"}, headers=h).status_code == 422
        assert c.put(f"/api/accounts/{acc}/config", json={"channel_slug": "streamer"}, headers=h).status_code == 200
        a = c.get("/api/status").json()["accounts"][0]
        assert a["config"]["channel_slug"] == "streamer" and a["estimate"]["usd_per_hour"] > 0
        assert c.post(f"/api/accounts/{acc}/pause", headers=h).status_code == 404   # no activa
