"""Servidor FastAPI local: OAuth callback, API REST y la interfaz web."""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
import webbrowser
from contextlib import asynccontextmanager
from html import escape

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

from .ai.providers import build_provider
from .config import RESOURCE_DIR, Settings, get_settings
from .crypto import TokenCipher
from .db import Database
from .kick import oauth
from .kick.api import KickAPIError, KickClient, TokenManager
from .logging_setup import setup_logging
from .media.transcribe import build_transcriber
from .models import SessionConfig
from .pipeline.manager import AppContext, SessionManager
from .updates import UpdateChecker
from .version import __version__

log = logging.getLogger("kickcomment")
STATIC_DIR = RESOURCE_DIR / "static"


class ApproveBody(BaseModel):
    text: str | None = None


class LabelBody(BaseModel):
    label: str


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or get_settings()
    pending_logins = oauth.PendingLogins()
    state: dict = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        missing = s.missing_required()
        if missing:
            log.error("Faltan variables en .env: %s", ", ".join(missing))
            raise SystemExit(f"Configura .env (faltan: {', '.join(missing)}). Ver README.")
        db = Database(s.db_path)
        http = httpx.AsyncClient(headers={"User-Agent": f"messages-ai/{__version__}"})
        cipher = TokenCipher(s.token_encryption_key.get_secret_value())
        tokens = TokenManager(s, db, cipher, http)
        ctx = AppContext(
            settings=s, db=db, http=http, tokens=tokens, kick=KickClient(s, http, tokens),
            transcriber=build_transcriber(s), provider=build_provider(s),
        )
        state["ctx"], state["mgr"], state["cipher"] = ctx, SessionManager(ctx), cipher
        updater = UpdateChecker(s.update_repo, s.data_dir / "update_check.json", enabled=s.update_check)
        state["updater"] = updater
        update_task = asyncio.create_task(updater.check(http)) if s.update_check else None
        log.info("Messages AI %s listo en http://localhost:%s  (IA: %s · %s, transcripción: %s)",
                 __version__, s.port, getattr(ctx.provider, "label", s.ai_provider), ctx.provider.model,
                 s.transcriber)
        yield
        if update_task and not update_task.done():
            update_task.cancel()
        await state["mgr"].stop_all()
        await http.aclose()
        db.close()

    app = FastAPI(title="Messages AI", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = s

    # --- Protección: solo localhost (anti DNS-rebinding y anti-CSRF desde otras webs) ---
    allowed_hosts = {f"localhost:{s.port}", f"127.0.0.1:{s.port}"}

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "")
        if host not in allowed_hosts:
            return JSONResponse({"detail": "Host no permitido"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and origin.split("://", 1)[-1] not in allowed_hosts:
                return JSONResponse({"detail": "Origen no permitido"}, status_code=403)
            if request.headers.get("x-kc") != "1":  # cabecera propia: obliga a preflight CORS
                return JSONResponse({"detail": "Falta cabecera X-KC"}, status_code=403)
        return await call_next(request)

    def mgr() -> SessionManager:
        return state["mgr"]

    def ctx() -> AppContext:
        return state["ctx"]

    async def guard(coro):
        try:
            return await coro
        except KeyError as exc:
            raise HTTPException(404, str(exc).strip("'\""))
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc))
        except KickAPIError as exc:
            raise HTTPException(502, str(exc))

    def guard_sync(fn, *args):
        try:
            return fn(*args)
        except KeyError as exc:
            raise HTTPException(404, str(exc).strip("'\""))

    # ---------------- UI ----------------
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    async def index():
        return FileResponse(STATIC_DIR / "index.html")

    # ---------------- OAuth ----------------
    @app.get("/login")
    async def login():
        verifier, challenge = oauth.make_pkce_pair()
        st = secrets.token_urlsafe(24)
        pending_logins.add(st, verifier)
        return RedirectResponse(oauth.build_authorize_url(s, st, challenge))

    @app.get("/callback")
    async def callback(request: Request, code: str | None = None, error: str | None = None):
        st = request.query_params.get("state")
        if error or not code or not st:
            return HTMLResponse(_page("Login cancelado o inválido", error or "Falta code/state"), 400)
        verifier = pending_logins.pop(st)
        if not verifier:
            return HTMLResponse(_page("Login caducado", "Vuelve a pulsar 'Conectar cuenta'."), 400)
        try:
            tok = await oauth.exchange_code(s, ctx().http, code, verifier)
            uid, name = await KickClient.me_with_token(s, ctx().http, tok["access_token"])
        except (oauth.KickAuthError, KickAPIError, httpx.HTTPError) as exc:
            log.error("Fallo en el login: %s", exc)
            return HTMLResponse(_page("Error en el login", str(exc)), 502)
        ctx().db.upsert_account(uid, name, state["cipher"].encrypt_json(tok))
        log.info("Cuenta conectada: %s (%s)", name, uid)
        return HTMLResponse(_page(f"Cuenta '{name}' conectada", "Ya puedes cerrar esta pestaña.", ok=True))

    # ---------------- API ----------------
    @app.get("/api/status")
    async def status():
        snap = mgr().snapshot()
        snap["version"] = __version__
        snap["update"] = state["updater"].info.public() if s.update_check else None
        return snap

    @app.post("/api/update/check")
    async def update_check():
        if not s.update_check:
            raise HTTPException(400, "El aviso de actualizaciones está desactivado (UPDATE_CHECK=false)")
        info = await state["updater"].check(ctx().http, force=True)
        return info.public()

    @app.put("/api/accounts/{account_id}/config")
    async def put_config(account_id: int, request: Request):
        if not ctx().db.get_account(account_id):
            raise HTTPException(404, "Cuenta no encontrada")
        try:
            cfg = SessionConfig.model_validate(await request.json())
        except ValidationError as exc:
            raise HTTPException(422, "; ".join(str(e["msg"]) for e in exc.errors()))
        restart = mgr().apply_config(account_id, cfg)
        if restart:
            await mgr().stop(account_id)
            await guard(mgr().start(account_id))
        return {"ok": True, "restarted": restart}

    @app.put("/api/accounts/{account_id}/label")
    async def put_label(account_id: int, body: LabelBody):
        ctx().db.set_label(account_id, body.label)
        return {"ok": True}

    @app.delete("/api/accounts/{account_id}")
    async def delete_account(account_id: int):
        await mgr().stop(account_id)
        try:
            tok = ctx().tokens.stored_token(account_id)
        except ValueError:
            tok = None
        if tok:
            try:
                await oauth.revoke(s, ctx().http, tok.get("refresh_token") or tok["access_token"],
                                   "refresh_token" if tok.get("refresh_token") else "access_token")
            except httpx.HTTPError as exc:
                log.warning("No se pudo revocar el token: %s", exc)
        ctx().db.delete_account(account_id)
        mgr().runners.pop(account_id, None)
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/start")
    async def start(account_id: int):
        await guard(mgr().start(account_id))
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/stop")
    async def stop(account_id: int):
        await mgr().stop(account_id)
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/pause")
    async def pause(account_id: int):
        guard_sync(mgr().pause, account_id)
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/resume")
    async def resume(account_id: int):
        guard_sync(mgr().resume, account_id)
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/pending/{pid}/approve")
    async def approve(account_id: int, pid: str, body: ApproveBody | None = None):
        runner = mgr().runners.get(account_id)
        if not runner:
            raise HTTPException(404, "Sesión no activa")
        await guard(runner.approve(pid, body.text if body else None))
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/pending/{pid}/reject")
    async def reject(account_id: int, pid: str):
        runner = mgr().runners.get(account_id)
        if runner:
            runner.reject(pid)
        return {"ok": True}

    @app.get("/api/accounts/{account_id}/log")
    async def message_log(account_id: int):
        return ctx().db.recent_messages(account_id, 50)

    @app.post("/api/panic")
    async def panic():
        await mgr().panic()
        return {"ok": True}

    @app.post("/api/panic/clear")
    async def clear_panic():
        mgr().clear_panic()
        return {"ok": True}

    return app


def _page(title: str, body: str, ok: bool = False) -> str:
    color = "#53fc18" if ok else "#ff5c5c"
    return (f"<!doctype html><meta charset=utf-8><title>{escape(title)}</title>"
            f"<body style='font-family:system-ui;background:#111;color:#eee;padding:40px'>"
            f"<h2 style='color:{color}'>{escape(title)}</h2><p>{escape(body)}</p>"
            f"<p><a style='color:#53fc18' href='/'>Volver al panel</a></p>")


def run() -> None:
    s = get_settings()
    setup_logging(s.log_level, s.data_dir)
    if s.host not in ("127.0.0.1", "localhost"):
        raise SystemExit("Por seguridad, HOST debe ser 127.0.0.1 o localhost")
    if os.environ.get("MESSAGESAI_NO_BROWSER") != "1":  # p. ej. al arrancar con Windows
        try:
            webbrowser.open(f"http://localhost:{s.port}/")
        except Exception:  # noqa: BLE001
            pass
    uvicorn.run(create_app(s), host=s.host, port=s.port, log_level="warning")


if __name__ == "__main__":
    run()
