"""Sincronización con Google entre dos PCs, contra un Google Drive simulado (respx)."""
import asyncio
import json
import re
import time
from urllib.parse import parse_qs, urlparse

import httpx
import respx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import user_settings
from app.cloud import google
from app.cloud.sync import GoogleSync
from app.config import Settings
from app.crypto import TokenCipher
from app.db import Database
from app.main import create_app
from app.models import SessionConfig


class FakeDrive:
    def __init__(self):
        self.files: dict[str, dict] = {}
        self.n = 0

    def install(self, router):
        router.post(google.TOKEN_URL).mock(side_effect=lambda r: httpx.Response(200, json={
            "access_token": "ya29", "refresh_token": "1//r", "expires_in": 3600}))
        router.get(google.USERINFO_URL).mock(return_value=httpx.Response(200, json={
            "sub": "42", "email": "yo@example.com", "name": "Yo"}))
        router.post(google.REVOKE_URL).mock(return_value=httpx.Response(200))
        router.get(google.DRIVE_FILES).mock(side_effect=self.list)
        router.get(url__regex=re.escape(google.DRIVE_FILES) + r"/\w+").mock(side_effect=self.get)
        router.post(google.DRIVE_UPLOAD).mock(side_effect=self.create)
        router.patch(url__regex=re.escape(google.DRIVE_UPLOAD) + r"/\w+").mock(side_effect=self.update)

    def _stamp(self):
        self.n += 1
        return f"2026-12-13T00:00:{self.n:02d}Z"

    def list(self, req):
        assert req.url.params["spaces"] == "appDataFolder"
        return httpx.Response(200, json={"files": [
            {"id": i, "name": f["name"], "modifiedTime": f["mt"]} for i, f in self.files.items()]})

    def get(self, req):
        assert req.url.params["alt"] == "media"
        return httpx.Response(200, content=self.files[req.url.path.rsplit("/", 1)[1]]["body"])

    def create(self, req):
        assert req.url.params["uploadType"] == "multipart"
        raw = req.content
        assert b'"parents": ["appDataFolder"]' in raw
        body = raw.split(b"Content-Type: application/json\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
        fid = f"f{len(self.files) + 1}"
        self.files[fid] = {"name": google.SYNC_FILE, "body": body, "mt": self._stamp()}
        return httpx.Response(200, json={"id": fid, "modifiedTime": self.files[fid]["mt"]})

    def update(self, req):
        assert req.url.params["uploadType"] == "media"
        fid = req.url.path.rsplit("/", 1)[1]
        self.files[fid].update(body=req.content, mt=self._stamp())
        return httpx.Response(200, json={"id": fid, "modifiedTime": self.files[fid]["mt"]})

    def data(self):
        (f,) = self.files.values()
        return json.loads(f["body"])


def make_pc(tmp_path, name, http, applied):
    d = tmp_path / name
    d.mkdir()
    key = Fernet.generate_key().decode()
    db = Database(d / "db.sqlite")

    async def on_applied(settings_changed, removed):
        applied.append((name, settings_changed, removed))

    g = GoogleSync("gid", "gsec", "http://127.0.0.1:8421/google/callback", d, db, TokenCipher(key), key, http,
                   on_applied=on_applied)
    return g, db, d, key


def test_two_pcs_share_everything(tmp_path):
    asyncio.run(_two_pcs(tmp_path))


async def _two_pcs(tmp_path):
    drive, applied = FakeDrive(), []
    with respx.mock(assert_all_called=False) as router:
        drive.install(router)
        async with httpx.AsyncClient() as http:
            a, db_a, dir_a, key_a = make_pc(tmp_path, "pcA", http, applied)
            b, db_b, dir_b, key_b = make_pc(tmp_path, "pcB", http, applied)

            # PC A: una cuenta de Kick con su configuración + la IA elegida en el panel
            acc = db_a.upsert_account(7, "streamer", a.cipher.encrypt_json(
                {"access_token": "kA", "refresh_token": "rA", "expires_at": time.time() + 100}))
            db_a.set_label(acc, "Minecraft")
            db_a.save_config(acc, SessionConfig(channel_slug="canal", game="Minecraft"))
            user_settings.save(dir_a, key_a, {"ai_provider": "groq", "ai_api_key": "gsk-1", "ai_model": "m"})

            assert await a.link("code", "verifier") == "yo@example.com"
            assert drive.data()["accounts"][0]["label"] == "Minecraft"

            # PC B (vacío): entra con la misma cuenta de Google y lo recupera todo
            await b.link("code", "verifier")
            (acc_b,) = db_b.list_accounts()
            assert (acc_b.username, acc_b.label) == ("streamer", "Minecraft")
            assert db_b.get_config(acc_b.id).channel_slug == "canal"
            assert b.cipher.decrypt_json(db_b.get_token_blob(acc_b.id))["access_token"] == "kA"
            assert user_settings.load(dir_b, key_b)["ai_api_key"] == "gsk-1"
            assert ("pcB", True, []) in applied

            # B refresca el token (más reciente): al sincronizar, A se queda con el nuevo
            db_b.set_token_blob(acc_b.id, b.cipher.encrypt_json(
                {"access_token": "kB", "refresh_token": "rB", "expires_at": time.time() + 9999}))
            await b.sync()
            await a.sync()
            assert a.cipher.decrypt_json(db_a.get_token_blob(acc))["access_token"] == "kB"

            # Ediciones simultáneas: cada PC conserva lo que cambió desde su última sincronización
            db_b.set_label(acc_b.id, "Fortnite")
            await b.sync()
            db_a.save_config(acc, SessionConfig(channel_slug="canal", game="Valorant"))
            await a.sync()  # A tenía un cambio propio: no lo pisa la nube
            assert db_a.get_config(acc).game == "Valorant"
            await b.sync()
            assert db_b.get_config(acc_b.id).game == "Valorant"

            # Cerrar sesión en A se propaga; volver a entrar en B también (gana lo más reciente)
            db_a.set_token_blob(acc, a.cipher.encrypt_json({"updated_at": time.time() + 10}))
            await a.sync()
            await b.sync()
            assert b.cipher.decrypt_json(db_b.get_token_blob(acc_b.id)).get("access_token") is None
            db_b.set_token_blob(acc_b.id, b.cipher.encrypt_json(
                {"access_token": "kC", "refresh_token": "rC", "expires_at": time.time() + 3600,
                 "updated_at": time.time() + 20}))
            await b.sync()
            await a.sync()
            assert a.cipher.decrypt_json(db_a.get_token_blob(acc))["access_token"] == "kC"

            # Borrar la cuenta en B la borra también en A
            db_b.delete_account(acc_b.id)
            await b.sync()
            await a.sync()
            assert db_a.list_accounts() == []
            assert ("pcA", False, [acc]) in applied

            # Salir no borra nada local y revoca el acceso
            await a.unlink()
            assert not a.linked and not (dir_a / "google.json").exists()


def test_google_login_route_uses_pkce_loopback(tmp_path):
    s = Settings(_env_file=None, data_dir=tmp_path, kick_client_id="c", kick_client_secret="s",
                 google_client_id="gid.apps.googleusercontent.com", google_client_secret="gs",
                 transcriber="none", update_check=False)
    with TestClient(create_app(s), base_url=f"http://localhost:{s.port}") as c:
        r = c.get("/google/login", follow_redirects=False)
        assert r.status_code == 307
        q = parse_qs(urlparse(r.headers["location"]).query)
        assert q["redirect_uri"] == ["http://127.0.0.1:8421/google/callback"]
        assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"]
        assert "https://www.googleapis.com/auth/drive.appdata" in q["scope"][0]
        g = c.get("/api/status").json()["google"]
        assert g["available"] and not g["linked"]
