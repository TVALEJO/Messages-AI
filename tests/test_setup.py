"""Arranque sin .env: Kick integrado, clave local automática e IA desde el panel."""
from fastapi.testclient import TestClient

from app import kick_builtin
from app.config import Settings, load_settings
from app.main import create_app

H = {"X-KC": "1"}


def test_builtin_kick_roundtrip(monkeypatch, tmp_path):
    ns: dict = {}
    exec(kick_builtin.render_module("cid-123", "s3cr3t-ñ"), ns)
    assert b"s3cr3t" not in ns["SECRET_X"]
    assert bytes(a ^ b for a, b in zip(ns["SECRET_X"], ns["PAD"])).decode() == "s3cr3t-ñ"
    monkeypatch.setattr(kick_builtin, "CLIENT_ID", "cid-123")
    monkeypatch.setattr(kick_builtin, "CLIENT_SECRET", "s3cr3t-ñ")
    s = Settings(_env_file=None, data_dir=tmp_path)
    assert s.kick_client_id == "cid-123" and s.kick_source == "builtin" and not s.missing_kick()


def test_local_key_is_created_once(tmp_path):
    a = Settings(_env_file=None, data_dir=tmp_path).token_encryption_key.get_secret_value()
    b = Settings(_env_file=None, data_dir=tmp_path).token_encryption_key.get_secret_value()
    assert a and a == b and (tmp_path / "secret.key").exists()


def test_app_starts_without_ai_and_saves_it_from_panel(tmp_path):
    s = Settings(_env_file=None, kick_client_id="cid", kick_client_secret="cs", data_dir=tmp_path,
                 transcriber="none", update_check=False)
    with TestClient(create_app(s), base_url=f"http://localhost:{s.port}") as c:
        st = c.get("/api/status").json()["setup"]
        assert st["kick_ready"] and not st["ai_ready"]
        assert c.post("/api/accounts/1/start", headers=H).status_code == 400
        r = c.put("/api/setup/ai", headers=H, json={"provider": "groq", "api_key": "", "model": "m"})
        assert r.status_code == 400  # falta la key
        r = c.put("/api/setup/ai", headers=H,
                  json={"provider": "groq", "api_key": "gsk-test", "model": "m", "transcriber": "none"})
        assert r.status_code == 200, r.text
        assert c.get("/api/status").json()["setup"]["ai_ready"]
        # se conserva la key si se vuelve a guardar sin escribirla
        assert c.put("/api/setup/ai", headers=H,
                     json={"provider": "groq", "model": "m2", "transcriber": "none"}).status_code == 200
    raw = (tmp_path / "user_settings.json").read_text(encoding="utf-8")
    assert "gsk-test" not in raw  # cifrada en disco
    again = load_settings(_env_file=None, data_dir=tmp_path)
    assert again.ai_provider == "groq" and again.resolved_ai_key() == "gsk-test" and again.ai_model == "m2"


def test_login_without_kick_app_explains(tmp_path):
    s = Settings(_env_file=None, data_dir=tmp_path, anthropic_api_key="k", transcriber="none",
                 update_check=False)
    with TestClient(create_app(s), base_url=f"http://localhost:{s.port}") as c:
        r = c.get("/login", follow_redirects=False)
        assert r.status_code == 503 and "releases" in r.text


def test_panel_assets_are_versioned_and_not_cached(tmp_path):
    from app.version import __version__

    s = Settings(_env_file=None, kick_client_id="c", kick_client_secret="s", data_dir=tmp_path,
                 transcriber="none", update_check=False)
    with TestClient(create_app(s), base_url=f"http://localhost:{s.port}") as c:
        r = c.get("/")
        assert f"app.js?v={__version__}" in r.text and "__V__" not in r.text
        assert r.headers["cache-control"] == "no-cache"
        assert c.get(f"/static/app.js?v={__version__}").headers["cache-control"] == "no-cache"


def test_logout_keeps_account_and_login_private(tmp_path, monkeypatch):
    import time as _t

    from app import main as main_mod

    opened = []
    monkeypatch.setattr(main_mod, "open_private", lambda url: opened.append(url) or "Edge")
    s = Settings(_env_file=None, kick_client_id="c", kick_client_secret="s", data_dir=tmp_path,
                 anthropic_api_key="k", transcriber="none", update_check=False)
    app = create_app(s)
    with respx_mock() as router, TestClient(app, base_url=f"http://localhost:{s.port}") as c:
        router.post("https://id.kick.com/oauth/revoke").mock(return_value=__import__("httpx").Response(200))
        ctx = app.router.lifespan_context  # noqa: F841 - el contexto ya está arrancado
        st = c.get("/api/status").json()
        assert st["accounts"] == []
        r = c.post("/api/accounts/login-private", headers=H)
        assert r.json() == {"opened": True, "browser": "Edge", "url": "http://localhost:8421/login"}
        assert opened == ["http://localhost:8421/login"]
        # simula una cuenta conectada
        from app.crypto import TokenCipher
        cipher = TokenCipher(s.token_encryption_key.get_secret_value())
        from app.db import Database
        db = Database(s.db_path)
        acc = db.upsert_account(7, "streamer", cipher.encrypt_json(
            {"access_token": "a", "refresh_token": "r", "expires_at": _t.time() + 3600}))
        db.close()
        assert c.get("/api/status").json()["accounts"][0]["logged_in"] is True
        assert c.post(f"/api/accounts/{acc}/logout", headers=H).status_code == 200
        a = c.get("/api/status").json()["accounts"][0]
        assert a["logged_in"] is False and a["account"]["username"] == "streamer"
        r = c.post(f"/api/accounts/{acc}/start", headers=H)
        assert r.status_code == 400 and "Volver a entrar" in r.json()["detail"]


def respx_mock():
    import respx

    return respx.mock(assert_all_called=False)
