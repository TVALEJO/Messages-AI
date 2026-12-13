"""Actualizaciones: comprobar (ETag, canal beta), descargar con SHA-256 y aplicar con vuelta atrás."""
import asyncio
import hashlib
import json
import shutil
import subprocess
import sys
import time
import zipfile

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app import update_helper
from app.config import Settings
from app.main import create_app
from app.updates import API_VERSION, Updater, UpdateError, is_newer, parse_sha256_file, parse_version

REPO = "TVALEJO/messages-ai"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
LIST = f"https://api.github.com/repos/{REPO}/releases?per_page=20"
DL = "https://github.com/TVALEJO/messages-ai/releases/download"


def run(coro):
    return asyncio.run(coro)


async def _with_http(fn):
    async with httpx.AsyncClient() as http:
        return await fn(http)


def mk(tmp_path, **kw):
    kw.setdefault("current", "1.2.1")
    return Updater(REPO, tmp_path, tmp_path, **kw)


def release(tag, prerelease=False, draft=False, assets=()):
    return {"tag_name": tag, "name": tag, "body": f"Cambios de {tag}", "html_url": f"https://github.com/{REPO}/releases/tag/{tag}",
            "published_at": "2026-12-13T00:00:00Z", "prerelease": prerelease, "draft": draft,
            "assets": [{"name": n, "size": s, "browser_download_url": f"{DL}/{tag}/{n}",
                        "url": f"https://api.github.com/repos/{REPO}/releases/assets/{i}"} for i, (n, s) in enumerate(assets)]}


# --------------------------------------------------------------------------- versiones
def test_semver_comparison():
    assert parse_version("v1.2.3") == (1, 2, 3) and parse_version("1.4") == (1, 4, 0)
    assert is_newer("v1.10.0", "1.9.9") and not is_newer("v1.2.1", "1.2.1")
    assert is_newer("v1.3.0", "1.3.0-beta.2")           # la estable gana a su beta
    assert is_newer("v1.3.0-beta.10", "1.3.0-beta.2")   # números, no texto
    assert is_newer("v1.3.0-rc.1", "1.3.0-beta.9")
    assert not is_newer("basura", "1.0.0")


def test_sha256_file_format():
    h = "a" * 64
    assert parse_sha256_file(f"{h}  MessagesAI.exe\n") == h
    with pytest.raises(UpdateError):
        parse_sha256_file("nada")


# --------------------------------------------------------------------------- comprobar
@respx.mock
def test_check_latest_with_etag_and_interval(tmp_path):
    route = respx.get(LATEST).mock(return_value=httpx.Response(200, headers={"ETag": 'W/"abc"'},
                                                               json=release("v9.0.0")))
    u = mk(tmp_path)
    info = run(_with_http(lambda h: u.check(h)))
    assert info["available"] and info["latest"] == "v9.0.0" and info["notes"] == "Cambios de v9.0.0"
    assert route.calls.last.request.headers["X-GitHub-Api-Version"] == API_VERSION
    run(_with_http(lambda h: u.check(h)))  # dentro de las 6 h no vuelve a consultar
    assert route.call_count == 1
    u2 = mk(tmp_path)  # tras reiniciar se recupera la cache
    assert u2.available and u2.etags[LATEST] == 'W/"abc"'
    u2.checked_at = time.time() - 7 * 3600
    route.mock(return_value=httpx.Response(304))
    run(_with_http(lambda h: u2.check(h)))
    assert route.calls.last.request.headers["If-None-Match"] == 'W/"abc"' and u2.available


@respx.mock
def test_beta_channel_includes_prereleases_but_not_drafts(tmp_path):
    respx.get(LIST).mock(return_value=httpx.Response(200, json=[
        release("v1.3.0-beta.2", prerelease=True), release("v1.4.0", draft=True), release("v1.2.1")]))
    u = mk(tmp_path, beta=True)
    assert run(_with_http(lambda h: u.check(h)))["latest"] == "v1.3.0-beta.2"


@respx.mock
def test_offline_off_mode_and_disabled(tmp_path):
    route = respx.get(LATEST).mock(side_effect=httpx.ConnectError("sin red"))
    u = mk(tmp_path)
    assert not run(_with_http(lambda h: u.check(h)))["available"]  # sin red: silencio
    off = mk(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, mode="off")
    calls = route.call_count
    run(_with_http(lambda h: off.check(h)))
    assert route.call_count == calls  # Desactivado: no consulta solo...
    run(_with_http(lambda h: off.check(h, force=True)))
    assert route.call_count == calls + 1  # ...pero «Buscar actualizaciones» sí


# --------------------------------------------------------------------------- descargar
def _ready_updater(tmp_path, payload: bytes, sha: str, kind="exe", url_prefix=DL):
    u = mk(tmp_path, kind=kind)
    name = "MessagesAI.exe" if kind == "exe" else "messages-ai-v9.0.0.zip"
    data = release("v9.0.0", assets=[(name, len(payload)), (name + ".sha256", 80)])
    if url_prefix != DL:
        for a in data["assets"]:
            a["browser_download_url"] = a["browser_download_url"].replace("https://", url_prefix)
    from app.updates import Release
    u.release = Release.from_api(data)
    respx.get(f"{DL}/v9.0.0/{name}").mock(return_value=httpx.Response(200, content=payload))
    respx.get(f"{DL}/v9.0.0/{name}.sha256").mock(return_value=httpx.Response(200, text=f"{sha}  {name}\n"))
    return u


@respx.mock
def test_download_verifies_sha256(tmp_path):
    payload = b"exe nuevo" * 1000
    u = _ready_updater(tmp_path, payload, hashlib.sha256(payload).hexdigest())
    st = run(_with_http(lambda h: u.download(h)))
    assert st["phase"] == "ready" and st["progress"] == 1.0 and u.downloaded.read_bytes() == payload
    assert mk(tmp_path, kind="exe").phase == "ready"  # tras reiniciar sigue lista


@respx.mock
def test_download_with_wrong_sha_is_discarded(tmp_path):
    u = _ready_updater(tmp_path, b"manipulado", "b" * 64)
    st = run(_with_http(lambda h: u.download(h)))
    assert st["phase"] == "error" and "SHA-256" in st["error"]
    assert not list((tmp_path / "updates").glob("*.exe*"))


def test_download_refuses_http(tmp_path):
    with respx.mock:
        u = _ready_updater(tmp_path, b"x", "c" * 64, url_prefix="http://")
        st = run(_with_http(lambda h: u.download(h)))
    assert st["phase"] == "error" and "HTTPS" in st["error"]


# --------------------------------------------------------------------------- aplicar (ayudante)
HEALTHY = "import json,sys,os; open(os.path.join(sys.argv[1],'update_health.json'),'w').write(json.dumps({'version':sys.argv[2]}))"


def _plan(tmp_path, kind, new, target, relaunch, new_version="9.0.0", timeout=20):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    return {"kind": kind, "pid": 0, "new": str(new), "app_dir": str(tmp_path / "app"), "target": str(target),
            "data_dir": str(data), "old_version": "1.2.1", "new_version": new_version, "relaunch": relaunch,
            "python": sys.executable, "health_timeout": timeout, "keep_backups": 2}


def test_safe_extract_rejects_zip_slip(tmp_path):
    for bad in ("../fuera.txt", "/abs.txt", "C:/win.txt", "a/../../b.txt"):
        z = tmp_path / "bad.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr(bad, "x")
        with pytest.raises(ValueError):
            update_helper.safe_extract(z, tmp_path / "out")


def _make_app(tmp_path):
    app = tmp_path / "app"
    (app / "app").mkdir(parents=True)
    (app / "app" / "version.py").write_text('__version__ = "1.2.1"')
    (app / "requirements.txt").write_bytes(b"fastapi\n")
    (app / "data").mkdir()
    (app / "data" / "kickcomment.db").write_text("DATOS DEL USUARIO")
    (app / ".env").write_text("SECRETO=1")
    new_zip = tmp_path / "new.zip"
    with zipfile.ZipFile(new_zip, "w") as zf:
        zf.writestr("app/version.py", '__version__ = "9.0.0"')
        zf.writestr("requirements.txt", "fastapi\n")
        zf.writestr("data/kickcomment.db", "NO DEBE PISAR")
    return app, new_zip


def test_zip_update_ok_keeps_user_data(tmp_path):
    app, new_zip = _make_app(tmp_path)
    plan = _plan(tmp_path, "zip", new_zip, app, [sys.executable, "-c", HEALTHY, str(tmp_path / "data"), "9.0.0"])
    res = update_helper.apply(plan)
    assert res["result"] == "ok", res
    assert "9.0.0" in (app / "app" / "version.py").read_text()
    assert (app / "data" / "kickcomment.db").read_text() == "DATOS DEL USUARIO"
    assert (app / ".env").read_text() == "SECRETO=1"
    assert (tmp_path / "data" / "backups" / "app-v1.2.1.zip").exists()


def test_zip_update_rolls_back_if_new_version_does_not_start(tmp_path):
    app, new_zip = _make_app(tmp_path)
    plan = _plan(tmp_path, "zip", new_zip, app, [sys.executable, "-c", "raise SystemExit(1)"], timeout=5)
    res = update_helper.apply(plan)
    assert res["result"] == "rolled_back" and "v1.2.1" in res["error"]
    assert "1.2.1" in (app / "app" / "version.py").read_text()


def test_exe_update_and_rollback(tmp_path):
    (tmp_path / "app").mkdir()
    target, new = tmp_path / "app" / "MessagesAI.exe", tmp_path / "new.exe"
    target.write_bytes(b"VIEJO")
    new.write_bytes(b"NUEVO")
    ok = update_helper.apply(_plan(tmp_path, "exe", new, target,
                                   [sys.executable, "-c", HEALTHY, str(tmp_path / "data"), "9.0.0"]))
    assert ok["result"] == "ok" and target.read_bytes() == b"NUEVO"
    assert (tmp_path / "data" / "backups" / "MessagesAI-v1.2.1.exe").read_bytes() == b"VIEJO"
    target.write_bytes(b"VIEJO")
    bad = update_helper.apply(_plan(tmp_path, "exe", new, target, [sys.executable, "-c", "pass"], timeout=5))
    assert bad["result"] == "rolled_back" and target.read_bytes() == b"VIEJO"


def test_backups_keep_only_two(tmp_path):
    for i in range(4):
        p = tmp_path / f"b{i}.zip"
        p.write_text("x")
        t = time.time() - (10 - i)
        import os
        os.utime(p, (t, t))
    update_helper.prune(tmp_path, 2)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["b2.zip", "b3.zip"]


@pytest.mark.skipif(not shutil.which("git"), reason="git no instalado")
def test_git_pull_refuses_local_changes(tmp_path):
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "a.txt").write_text("1")
    git("add", ".")
    git("commit", "-qm", "init")
    (tmp_path / "a.txt").write_text("cambio local")
    u = Updater(REPO, tmp_path / "d", tmp_path, kind="git")
    with pytest.raises(UpdateError, match="cambios locales"):
        u.git_pull()


# --------------------------------------------------------------------------- API
def test_update_settings_endpoint_persists(tmp_path):
    s = Settings(_env_file=None, kick_client_id="c", kick_client_secret="s", data_dir=tmp_path,
                 transcriber="none")
    with respx.mock(assert_all_called=False) as router:
        router.get(LATEST).mock(return_value=httpx.Response(200, json=release("v1.0.0")))
        with TestClient(create_app(s), base_url=f"http://localhost:{s.port}") as c:
            r = c.put("/api/settings/update", headers={"X-KC": "1"},
                      json={"mode": "auto", "beta": True, "interval_hours": 12})
            assert r.status_code == 200 and r.json()["mode"] == "auto" and r.json()["beta"] is True
            st = c.get("/api/status").json()["update"]
            assert st["interval_hours"] == 12 and st["current"]
            assert c.post("/api/update/apply", headers={"X-KC": "1"}).status_code == 400  # nada que aplicar
    saved = json.loads((tmp_path / "user_settings.json").read_text())
    assert saved["update_mode"] == "auto" and saved["update_beta"] is True
    assert json.loads((tmp_path / "update_health.json").read_text())["version"]
