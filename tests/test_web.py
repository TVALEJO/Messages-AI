"""Versión web: quién entra, y un PC que se vincula y le pasa el relevo (sin red)."""
import re
import time
from contextlib import contextmanager
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import user_settings
from app.ai import pool as ai_pool
from app.config import Settings, load_settings
from app.crypto import TokenCipher
from app.db import Database
from app.main import create_app
from app.models import SessionConfig
from app.pipeline.session_runner import SessionRunner
from app.web import challenge_of

URL = "https://web.test"
H = {"X-KC": "1"}


def make(tmp_path, name, **kw):
    return Settings(_env_file=None, kick_client_id=kw.pop("cid", "cid"), kick_client_secret="cs",
                    token_encryption_key=Fernet.generate_key().decode(), transcriber="none",
                    data_dir=tmp_path / name, update_check=False, **kw)


def add_account(s, uid, name, slug="canal", at=None):
    db = Database(s.db_path)
    now = at or time.time()
    tok = {"access_token": f"at-{name}", "refresh_token": f"rt-{name}", "expires_at": now + 7200, "updated_at": now}
    i = db.upsert_account(uid, name, TokenCipher(s.token_encryption_key.get_secret_value()).encrypt_json(tok))
    db.save_config(i, SessionConfig(channel_slug=slug, game="del PC"))
    db.close()
    return i


@pytest.fixture(autouse=True)
def idle_runner(monkeypatch):
    """Las sesiones «corren» sin tocar la red."""
    import asyncio

    async def loop(self):
        await asyncio.sleep(3600)
    monkeypatch.setattr(SessionRunner, "_loop", loop)


@contextmanager
def kick(user):
    """Kick simulado: `user` es (id, nombre) de quien inicia sesión."""
    with respx.mock(assert_all_called=False) as r:
        r.post("https://id.kick.com/oauth/token").mock(return_value=httpx.Response(200, json={
            "access_token": "nuevo", "refresh_token": "r", "expires_in": 7200}))
        r.post("https://id.kick.com/oauth/revoke").mock(return_value=httpx.Response(200))
        r.get("https://api.kick.com/public/v1/users").mock(side_effect=lambda _: httpx.Response(
            200, json={"data": [{"user_id": user[0], "name": user[1]}]}))
        yield r


def kick_login(c, start="/entrar/kick"):
    r = c.get(start, follow_redirects=False)
    q = parse_qs(urlparse(r.headers["location"]).query)
    return q, c.get(f"/callback?code=x&state={q['state'][0]}", follow_redirects=False)


def web_client(s):
    return TestClient(create_app(s), base_url=URL)


def test_solo_entra_el_dueno(tmp_path):
    s = make(tmp_path, "web", public_url=URL + "/", web_owner="@TVALEJ0")
    user = [99, "otro"]
    with kick(user), web_client(s) as c:
        assert c.get("/healthz", headers={"host": "127.0.0.1"}).json()["ok"]
        assert c.get("/", follow_redirects=False).headers["location"] == "/entrar"
        assert c.get("/api/status").status_code == 401
        assert c.post("/api/panic", headers=H).status_code == 401
        assert c.get("/login", follow_redirects=False).headers["location"] == "/entrar"
        assert c.get("/entrar", headers={"host": "evil.com"}).status_code == 403
        assert c.get("/api/sync").status_code == 401
        assert "Entrar con Kick" in c.get("/entrar").text

        q, r = kick_login(c)
        assert q["scope"] == ["user:read"] and q["redirect_uri"] == [URL + "/callback"]
        assert r.status_code == 403 and c.get("/api/status").status_code == 401

        user[:] = [7, "TVALEJ0"]
        _, r = kick_login(c)
        ck = r.headers["set-cookie"]
        assert r.headers["location"] == "/" and "__Host-mai=" in ck and "HttpOnly" in ck and "Secure" in ck
        st = c.get("/api/status")
        assert st.status_code == 200 and st.json()["accounts"] == []   # entrar no añade la cuenta
        assert st.json()["web"]["mode"] == "server" and st.headers["x-frame-options"] == "DENY"

        # con sesión siguen valiendo las defensas contra otras webs, y lo del PC no existe
        assert c.post("/api/panic").status_code == 403
        assert c.post("/api/panic", headers={**H, "Origin": "https://evil.com"}).status_code == 403
        for path in ("/api/exit", "/api/accounts/login-private"):
            assert c.post(path, headers=H, json={}).status_code == 403
        assert c.get("/api/sync").status_code == 401                   # la cookie no vale para lo del PC

        # el cajón de la web es solo del dueño, va cifrado y no viaja en la sincronización
        acc = add_account(s, 50, "cuenta")
        vault = f"/api/accounts/{acc}/vault"
        item = c.post(vault, headers=H, json={"title": "Kick", "user": "a@b.c", "secret": "CLAVE-WEB"}).json()["id"]
        assert "CLAVE-WEB" not in c.get(vault).text
        assert c.post(f"{vault}/{item}/reveal", headers=H).json()["secret"] == "CLAVE-WEB"
        assert c.post(f"{vault}/{item}/reveal").status_code == 403
        assert TestClient(c.app, base_url=URL).get(vault).status_code == 401
        assert b"CLAVE-WEB" not in b"".join(p.read_bytes() for p in s.data_dir.glob("*") if p.is_file())

        # la sesión no está en claro en el disco y se puede cerrar
        assert c.cookies["__Host-mai"] not in (s.data_dir / "web.json").read_text()
        c.post("/api/web/logout", headers=H)
        assert c.get("/api/status").status_code == 401

        # otro usuario con el mismo nombre (cuenta renombrada) no entra
        user[:] = [8, "TVALEJ0"]
        assert kick_login(c)[1].status_code == 403


def test_el_dueno_deja_entrar_a_otra_cuenta(tmp_path):
    s = make(tmp_path, "web", public_url=URL, web_owner="yo")
    add_account(s, 50, "conectada")
    user = [7, "yo"]
    with kick(user), web_client(s) as c:
        app = c.app
        amigo = TestClient(app, base_url=URL)   # otro navegador, mismo servidor
        kick_login(c)
        user[:] = [8, "otra"]
        _, r = kick_login(amigo)
        assert r.status_code == 403 and "necesita permiso" in r.text
        assert c.get("/api/status").json()["web"]["access"] == [
            {"id": 8, "name": "otra", "on": False, "asked": True},
            {"id": 50, "name": "conectada", "on": False, "asked": False}]
        # sin permiso no se lo puede dar a sí misma, y no se aceptan cuentas que Kick no ha identificado
        assert amigo.put("/api/web/access/8", headers=H, json={"on": True}).status_code == 401
        assert c.put("/api/web/access/999", headers=H, json={"on": True}).status_code == 404
        assert c.put("/api/web/access/8", headers=H, json={"on": True}).status_code == 200

        _, r = kick_login(amigo)
        assert r.headers["location"] == "/"
        st = amigo.get("/api/status")
        assert st.status_code == 200 and st.json()["web"]["access"] is None
        assert amigo.put("/api/web/access/50", headers=H, json={"on": True}).status_code == 403
        user[:] = [9, "otra"]                          # mismo nombre, otra persona
        assert kick_login(TestClient(app, base_url=URL))[1].status_code == 403

        # «salir en todos» de una invitada no echa al dueño
        assert amigo.post("/api/web/logout?everywhere=true", headers=H).status_code == 200
        assert amigo.get("/api/status").status_code == 401 and c.get("/api/status").status_code == 200

        # al quitarle el acceso caen su sesión y el PC que vinculó
        user[:] = [8, "otra"]
        kick_login(amigo)
        ver = "v" * 50
        code = amigo.post("/api/link/approve", headers=H, json={"challenge": challenge_of(ver), "name": "PC"}).json()["code"]
        tok = c.post("/api/sync/token", headers=H, json={"code": code, "verifier": ver, "kick_client_id": "cid"}).json()["token"]
        auth = {"Authorization": f"Bearer {tok}"}
        assert c.get("/api/sync", headers=auth).status_code == 200
        assert c.put("/api/web/access/8", headers=H, json={"on": False}).status_code == 200
        assert amigo.get("/api/status").status_code == 401 and c.get("/api/sync", headers=auth).status_code == 401
        assert kick_login(amigo)[1].status_code == 403


def test_la_respuesta_de_kick_solo_vale_en_su_navegador(tmp_path):
    s = make(tmp_path, "web", public_url=URL, web_owner="yo")
    with kick((7, "yo")), web_client(s) as c:
        loc = c.get("/entrar/kick", follow_redirects=False).headers["location"]
        st = parse_qs(urlparse(loc).query)["state"][0]
        c.cookies.clear()
        assert c.get(f"/callback?code=x&state={st}", follow_redirects=False).status_code == 400


def test_enlace_para_que_un_amigo_conecte_su_cuenta(tmp_path):
    s = make(tmp_path, "web", public_url=URL, web_owner="yo")
    user = [7, "yo"]
    with kick(user), web_client(s) as c:
        kick_login(c)
        path = c.post("/api/accounts/invite", headers=H).json()["url"].removeprefix(URL)
        c.cookies.clear()
        user[:] = [20, "amigo"]
        assert "podrá escribir" in c.get(path).text
        q, r = kick_login(c, path + "/kick")
        assert "chat:write" in q["scope"][0] and "amigo" in r.text
        assert c.get("/api/status").status_code == 401                 # el amigo no entra en tu panel
        assert c.get(path).status_code == 404                          # un solo uso
        assert [a.username for a in Database(s.db_path).list_accounts()] == ["amigo"]


def test_public_url_segura(tmp_path):
    for bad in ("http://web.test", "https://web.test/ruta", "ftp://x", "https://a@b.com"):
        with pytest.raises(ValueError):
            make(tmp_path, "x", public_url=bad)


def test_pc_se_vincula_y_pasa_el_relevo(tmp_path):
    ws = make(tmp_path, "web", public_url=URL, web_owner="yo")
    ps = make(tmp_path, "pc", port=8421)
    a1, _ = add_account(ps, 1, "uno"), add_account(ps, 2, "dos")
    key = ps.token_encryption_key.get_secret_value()
    user_settings.save(ps.data_dir, key, {"transcriber": "none"})
    ai_pool.save(ps.data_dir, key, [{"id": "k", "provider": "openai", "key": "sk-1", "model": "m", "enabled": True}])
    ps = load_settings(_env_file=None, **ps.model_dump(include={"kick_client_id", "kick_client_secret", "data_dir",
                                                              "token_encryption_key", "update_check", "port"}))

    with kick((7, "yo")) as router, web_client(ws) as web, \
            TestClient(create_app(ps), base_url="http://localhost:8421") as pc:
        kick_login(web)
        device = TestClient(web.app, base_url=URL)  # el PC no comparte la cookie del navegador
        device.portal = web.portal
        online, sent = [True], []

        def forward(req):
            if not online[0]:
                raise httpx.ConnectError("sin red")
            sent.append(req.content)
            r = device.request(req.method, req.url.raw_path.decode(), content=req.content,
                               headers={k: v for k, v in req.headers.items() if k in ("authorization", "x-kc", "content-type")})
            return httpx.Response(r.status_code, content=r.content, headers={"content-type": "application/json"})
        router.route(url__startswith=URL).mock(side_effect=forward)

        place = lambda c: c.get("/api/status").json()["web"]["place"]
        running = lambda c: sorted(a["account"]["username"] for a in c.get("/api/status").json()["accounts"] if a["running"])
        status_of = lambda c, n: next(a for a in c.get("/api/status").json()["accounts"] if a["account"]["username"] == n)

        assert pc.post(f"/api/accounts/{a1}/start", headers=H).status_code == 200
        assert pc.post(f"/api/accounts/{a1}/vault", headers=H, json={"user": "a", "secret": "SECRETA"}).status_code == 200
        assert pc.post("/api/web/link", headers=H, json={"url": "http://web.test"}).status_code == 400

        def link():
            q = parse_qs(urlparse(pc.post("/api/web/link", headers=H, json={"url": "web.test"}).json()["url"]).query)
            html = web.get("/vincular", params={k: v[0] for k, v in q.items()}).text
            assert "Vincular este PC" in html
            code = web.post("/api/link/approve", headers=H, json={"challenge": q["challenge"][0], "name": "PC"}).json()["code"]
            # quien robe el código no puede usarlo: falta el verificador, que no sale del PC
            assert web.post("/api/sync/token", headers=H, json={"code": code, "verifier": "x", "kick_client_id": "otra"}).status_code == 400
            return pc.get("/sync/callback", params={"code": code, "state": q["state"][0]})

        r = link()
        assert r.status_code == 200, r.text
        # todo está en la web, comenta allí la que estaba activa, y el PC ha parado
        assert place(pc) == place(web) == "web" and running(web) == ["uno"] and running(pc) == []
        assert status_of(web, "dos")["config"]["game"] == "del PC"
        assert web.get("/api/ai/pool").json()["entries"][0]["provider"] == "openai"
        assert any(b"at-dos" in b for b in sent) and not any(b"SECRETA" in b for b in sent)  # el cajón no se sube
        assert pc.post(f"/api/accounts/{a1}/start", headers=H).status_code == 400   # nunca en los dos sitios

        # un cambio en el móvil llega al PC, y uno del PC a la web
        w2 = status_of(web, "dos")
        web.put(f"/api/accounts/{w2['account']['id']}/config", headers=H, json={**w2["config"], "game": "desde el móvil"})
        assert pc.post("/api/web/sync", headers=H).status_code == 200
        assert status_of(pc, "dos")["config"]["game"] == "desde el móvil"
        p1 = status_of(pc, "uno")
        pc.put(f"/api/accounts/{a1}/config", headers=H, json={**p1["config"], "channel_slug": "nuevo"})
        pc.post("/api/web/sync", headers=H)
        assert status_of(web, "uno")["config"]["channel_slug"] == "nuevo" and running(web) == ["uno"]

        # el permiso renovado en la web (el más reciente) gana al antiguo del PC
        wdb, cipher = Database(ws.db_path), TokenCipher(ws.token_encryption_key.get_secret_value())
        wid = status_of(web, "uno")["account"]["id"]
        wdb.set_token_blob(wid, cipher.encrypt_json({"access_token": "renovado", "refresh_token": "r2",
                                                     "expires_at": time.time() + 7200, "updated_at": time.time() + 5}))
        # volver al PC: la web para, y el PC sigue con la misma cuenta y el último permiso
        assert pc.post("/api/web/place", headers=H, json={"place": "pc"}).status_code == 200
        assert place(web) == "pc" and running(web) == [] and running(pc) == ["uno"]
        pcipher = TokenCipher(ps.token_encryption_key.get_secret_value())
        assert pcipher.decrypt_json(Database(ps.db_path).get_token_blob(a1))["access_token"] == "renovado"
        assert web.post(f"/api/accounts/{wid}/start", headers=H).status_code == 400

        # desde el móvil: pide el relevo y el PC lo cede en su siguiente consulta
        assert web.post("/api/web/place", headers=H, json={"place": "web"}).json()["taking"] is True
        assert running(web) == []
        pc.post("/api/web/sync", headers=H)
        assert running(pc) == [] and running(web) == ["uno"] and place(pc) == "web"

        # si la web no responde, el PC no se queda sin cuentas a medias
        pc.post("/api/web/place", headers=H, json={"place": "pc"})
        online[0] = False
        assert pc.post("/api/web/place", headers=H, json={"place": "web"}).status_code == 502
        assert running(pc) == ["uno"]
        online[0] = True

        # borrar una cuenta o la última key en el PC también la quita de la web
        pc.delete(f"/api/accounts/{status_of(pc, 'dos')['account']['id']}", headers=H)
        pc.delete("/api/ai/pool/k", headers=H)
        pc.post("/api/web/sync", headers=H)
        assert [a["account"]["username"] for a in web.get("/api/status").json()["accounts"]] == ["uno"]
        assert web.get("/api/ai/pool").json()["entries"] == []

        # quitar el PC desde la web le corta el acceso
        dev = web.get("/api/status").json()["web"]["devices"]
        assert len(dev) == 1 and web.delete(f"/api/web/devices/{dev[0]['id']}", headers=H).status_code == 200
        assert pc.post("/api/web/sync", headers=H).status_code == 502


def test_la_web_sigue_sola_tras_reiniciar_el_servidor(tmp_path):
    ws = make(tmp_path, "web", public_url=URL, web_owner="yo", openai_api_key="k", ai_provider="openai", ai_model="m")
    i = add_account(ws, 1, "uno")
    for expected in (False, True):
        with kick((7, "yo")), web_client(ws) as c:
            kick_login(c)
            time.sleep(0.2)
            assert c.get("/api/status").json()["accounts"][0]["running"] is expected
            assert c.post(f"/api/accounts/{i}/start", headers=H).status_code == 200


def test_otra_app_de_kick_no_se_vincula(tmp_path):
    ws = make(tmp_path, "web", public_url=URL, web_owner="yo")
    with web_client(ws) as c:
        r = c.post("/api/sync/token", headers=H, json={"code": "x", "verifier": "y", "kick_client_id": "otra"})
        assert r.status_code == 400 and re.search("otra app de Kick", r.text)


def test_railway(tmp_path, monkeypatch):
    from app import main
    from app.media.transcribe import AutoTranscriber, NoTranscriber, build_transcriber
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "production")
    monkeypatch.setattr(main, "setup_logging", lambda *a: None)

    def start_error(s):
        monkeypatch.setattr(main, "get_settings", lambda: s)
        with pytest.raises(SystemExit) as e:
            main.run()
        return str(e.value)
    assert "Generate Domain" in start_error(make(tmp_path, "a", web_owner="yo"))
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "x.up.railway.app")
    s = make(tmp_path, "b", web_owner="yo")
    assert "/data" in start_error(s)
    assert s.kick_redirect_uri == "https://x.up.railway.app/callback"
    # sin Whisper local: el audio va por API o no va
    auto = s.model_copy(update={"transcriber": "auto"})
    assert isinstance(build_transcriber(auto), NoTranscriber)
    assert isinstance(build_transcriber(s.model_copy(update={"transcriber": "local"})), NoTranscriber)
    groq = ai_pool.new_entry("groq", "gsk_x", "m")
    assert isinstance(build_transcriber(auto, [groq]), AutoTranscriber)


def test_dos_pc_con_cuentas_distintas_se_juntan(tmp_path):
    """Cada PC tiene sus cuentas y sus keys: al vincular los dos con la web no se pierde ninguna."""
    ws = make(tmp_path, "web", public_url=URL, web_owner="yo")
    pcs = []
    for n, uids, keys in (("pc1", (1, 2), ("sk-1", "sk-comun")), ("pc2", (3, 4), ("sk-2", "sk-comun"))):
        s = make(tmp_path, n, port=8421)
        ids = [add_account(s, u, f"cuenta{u}", slug=f"canal{u}") for u in uids]
        ai_pool.save(s.data_dir, s.token_encryption_key.get_secret_value(), [
            {"id": f"{n}-{k}", "provider": "openai", "key": k, "model": "m", "enabled": True} for k in keys])
        pcs.append((load_settings(_env_file=None, **s.model_dump(include={
            "kick_client_id", "kick_client_secret", "data_dir", "token_encryption_key", "update_check", "port"})), ids))

    names = lambda c: sorted(a["account"]["username"] for a in c.get("/api/status").json()["accounts"])
    running = lambda c: sorted(a["account"]["username"] for a in c.get("/api/status").json()["accounts"] if a["running"])
    with kick((7, "yo")) as router, web_client(ws) as web, \
            TestClient(create_app(pcs[0][0]), base_url="http://localhost:8421") as pc1, \
            TestClient(create_app(pcs[1][0]), base_url="http://localhost:8421") as pc2:
        kick_login(web)
        device = TestClient(web.app, base_url=URL)
        device.portal = web.portal

        def forward(req):
            r = device.request(req.method, req.url.raw_path.decode(), content=req.content,
                               headers={k: v for k, v in req.headers.items() if k in ("authorization", "x-kc", "content-type")})
            return httpx.Response(r.status_code, content=r.content, headers={"content-type": "application/json"})
        router.route(url__startswith=URL).mock(side_effect=forward)

        for pc, (_, ids) in zip((pc1, pc2), pcs):
            assert pc.post(f"/api/accounts/{ids[0]}/start", headers=H).status_code == 200
            q = parse_qs(urlparse(pc.post("/api/web/link", headers=H, json={"url": "web.test"}).json()["url"]).query)
            code = web.post("/api/link/approve", headers=H, json={"challenge": q["challenge"][0], "name": "PC"}).json()["code"]
            r = pc.get("/sync/callback", params={"code": code, "state": q["state"][0]})
            assert r.status_code == 200, r.text
        assert pc1.post("/api/web/sync", headers=H).status_code == 200

        for c in (web, pc1, pc2):
            assert names(c) == ["cuenta1", "cuenta2", "cuenta3", "cuenta4"]
        assert running(web) == ["cuenta1", "cuenta3"] and running(pc1) == running(pc2) == []
    for s in (ws, pcs[0][0], pcs[1][0]):
        entries, _ = ai_pool.load(s.data_dir, s.token_encryption_key.get_secret_value())
        assert [e["key"] for e in entries] == ["sk-1", "sk-comun", "sk-2"]
