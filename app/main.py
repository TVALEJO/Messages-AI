"""Servidor FastAPI local: OAuth callback, API REST y la interfaz web."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import shutil
import socket
import sys
import time
import webbrowser
from contextlib import asynccontextmanager
from html import escape
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from .ai import costs as ai_costs
from .ai import detect as ai_detect
from .ai import pool as ai_pool
from .ai.providers import build_provider
from .browser import open_private, open_profile
from .cloud import google
from .cloud.sync import FORMAT, GoogleSync, _fresh
from .cloud.web_sync import WebSync
from .web import WebState, check_public_url, link_page
from .web import page as web_page
from . import backup, lifecycle, user_settings
from .ai.presets import PRESETS
from .kick.chat import ChatFeed
from .notify import Notifier, NotifyError
from .config import RESOURCE_DIR, Settings, get_settings, load_settings
from .crypto import TokenCipher
from .db import Database
from .kick import oauth
from .kick.api import KickAPIError, KickClient, TokenManager
from .logging_setup import setup_logging
from .media.transcribe import build_transcriber
from .models import SessionConfig
from .pipeline.manager import AppContext, SessionManager
from .config import BASE_DIR, FROZEN
from .updates import Updater, UpdateError, install_kind, write_health
from .version import __version__

log = logging.getLogger("kickcomment")
STATIC_DIR = RESOURCE_DIR / "static"
# En la web no existen: actúan sobre el propio PC
PC_ONLY = re.compile(r"^/(google/|sync/callback|api/(exit$|update/|google/|settings/update$|accounts/login-private$))")
PUBLIC = re.compile(r"^/(entrar(/kick)?$|callback$|static/|conectar/|api/sync/token$)")


class ApproveBody(BaseModel):
    text: str | None = None


class CodeBody(BaseModel):
    code: str = Field(max_length=200)
    verifier: str = Field(max_length=200)
    kick_client_id: str = ""


class ApproveLinkBody(BaseModel):
    challenge: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    name: str = Field(default="PC", max_length=60)


class AccessBody(BaseModel):
    on: bool


class SyncBody(BaseModel):
    base: str
    snapshot: dict


class PlaceBody(BaseModel):
    place: Literal["web", "pc"]
    running: list[int] | None = None


class WebLinkBody(BaseModel):
    url: str = Field(max_length=200)


class LabelBody(BaseModel):
    label: str


class VaultBody(BaseModel):
    """Una entrada del cajón de claves. `secret` None al editar = conservar la clave guardada."""
    title: str = Field(default="", max_length=60)
    user: str = Field(default="", max_length=200)
    secret: str | None = Field(default=None, max_length=1000, repr=False)
    note: str = Field(default="", max_length=500)


class NotifyBody(BaseModel):
    kind: Literal["webhook", "channel", "dm"]
    target: str = Field(default="", max_length=40)
    secret: str = Field(default="", max_length=300, repr=False)   # vacío = conservar el guardado


class BackupBody(BaseModel):
    password: str = Field(max_length=200, repr=False)


class RestoreBody(BackupBody):
    data: str = Field(max_length=20_000_000, repr=False)


class ApplyBody(BaseModel):
    stop_sessions: bool = False


class UpdateSettingsBody(BaseModel):
    mode: Literal["auto", "ask", "off"] = "ask"
    beta: bool = False
    interval_hours: float = Field(default=6.0, ge=1, le=168)


class DetectBody(BaseModel):
    api_key: str = ""
    provider: str = ""          # vacío = adivinarlo por la key
    base_url: str = ""


class PoolAddBody(BaseModel):
    api_key: str = ""
    provider: str = ""           # vacío = adivinarlo por la key
    model: str = ""              # vacío = elegirlo solo
    base_url: str = ""
    label: str = ""


class PoolEditBody(BaseModel):
    label: str | None = None
    model: str | None = None
    enabled: bool | None = None
    primary: bool = False


class PoolSettingsBody(BaseModel):
    auto: bool


class TranscriberBody(BaseModel):
    transcriber: str
    transcribe_api_key: str = ""


class AISetupBody(BaseModel):
    provider: str
    api_key: str = ""            # vacío = conservar la guardada
    model: str = ""
    base_url: str = ""
    transcriber: str = "auto"
    transcribe_api_key: str = ""


def _build_ai(s: Settings):
    """Proveedor (el pool, si hay keys en él) + transcriptor, o (None, None) si falta configurar la IA."""
    if s.missing_ai():
        return None, None
    entries, auto = ai_pool.load(s.data_dir, s.token_encryption_key.get_secret_value())
    provider = ai_pool.build(s, entries, auto) if entries else build_provider(s)
    if provider is None:
        return None, None
    return provider, build_transcriber(s, entries, auto)


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or get_settings()
    pending_logins = oauth.PendingLogins()
    state: dict = {}
    web = WebState(s.data_dir, s.web_owner) if s.web_mode else None
    moving = asyncio.Lock()  # un solo traspaso PC <-> web a la vez

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if s.missing_kick():
            log.error("Esta copia no trae la app de Kick integrada ni KICK_CLIENT_ID/SECRET en .env")
        if s.missing_ai():
            log.warning("IA sin configurar: elígela en el panel (%s)", ", ".join(s.missing_ai()))
        db = Database(s.db_path)
        http = httpx.AsyncClient(headers={"User-Agent": f"messages-ai/{__version__}"})
        cipher = TokenCipher(s.token_encryption_key.get_secret_value())
        tokens = TokenManager(s, db, cipher, http)
        try:
            ai_pool.migrate(s.data_dir, s.token_encryption_key.get_secret_value())
        except Exception:  # noqa: BLE001
            log.exception("No se pudo pasar la key guardada al pool")
        try:
            provider, transcriber = _build_ai(s)
        except Exception as exc:  # noqa: BLE001
            log.error("La configuración de IA no es válida: %s", exc)
            provider, transcriber = None, None
        ctx = AppContext(
            settings=s, db=db, http=http, tokens=tokens, kick=KickClient(s, http, tokens),
            transcriber=transcriber, provider=provider,
            notifier=Notifier(s.data_dir, cipher, http, "web" if web else "PC"),
            chat=ChatFeed(s, http) if web else None,
        )
        state["ctx"], state["mgr"], state["cipher"] = ctx, SessionManager(ctx), cipher

        async def on_cloud_applied(settings_changed: bool, removed: list[int]) -> None:
            for acc_id in removed:
                await state["mgr"].stop(acc_id)
                state["mgr"].runners.pop(acc_id, None)
            if settings_changed:
                reload_ai()

        gsync = GoogleSync(s.google_client_id, s.google_client_secret.get_secret_value(), s.google_redirect_uri,
                           s.data_dir, db, cipher, s.token_encryption_key.get_secret_value(), http,
                           on_applied=on_cloud_applied)
        state["gsync"] = gsync
        sync_task = asyncio.create_task(gsync.loop()) if gsync.available else None
        if gsync.linked:
            kick_sync()
        gsync.apply_config = apply_config
        wsync = None
        if not web:
            wsync = WebSync(s.data_dir, db, cipher, s.token_encryption_key.get_secret_value(), http,
                            on_applied=on_cloud_applied, kick_client_id=s.kick_client_id)
            wsync.apply_config, wsync.on_remote = apply_config, follow_web
        state["wsync"] = wsync
        web_task = asyncio.create_task(wsync.loop(15) if wsync else resume_running())
        fix_task = asyncio.create_task(fix_image_models())
        price_task = asyncio.create_task(load_prices())
        updater = Updater(s.update_repo, s.data_dir, BASE_DIR, kind=install_kind(FROZEN, BASE_DIR),
                          token=s.update_github_token.get_secret_value(), mode=s.update_mode,
                          beta=s.update_beta, interval_hours=s.update_interval_hours, enabled=s.update_check)
        state["updater"] = updater
        if updater.last_result:
            log.info("Resultado de la última actualización: %s", updater.last_result)
        update_task = asyncio.create_task(updater.loop(http, busy=sessions_busy, apply_now=apply_update)) \
            if s.update_check else None
        extra_tasks = [asyncio.create_task(web_updates()), asyncio.create_task(chat_cleanup())] if web else []
        write_health(s.data_dir)  # el ayudante de actualización espera esta señal
        log.info("Messages AI %s listo en http://localhost:%s  (IA: %s · %s, transcripción: %s)",
                 __version__, s.port, getattr(provider, "label", s.ai_provider),
                 provider.model if provider else "sin configurar", s.transcriber)
        yield
        for t in (update_task, sync_task, web_task, fix_task, price_task, *extra_tasks):
            if t and not t.done():
                t.cancel()
        await state["mgr"].stop_all()
        await http.aclose()
        db.close()

    app = FastAPI(title="Messages AI", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = s

    # --- Protección: solo localhost (anti DNS-rebinding y anti-CSRF desde otras webs) ---
    allowed_hosts = {f"localhost:{s.port}", f"127.0.0.1:{s.port}"}

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if web:
            return await web_guard(request, call_next)
        host = request.headers.get("host", "")
        if host not in allowed_hosts:
            return JSONResponse({"detail": "Host no permitido"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and origin.split("://", 1)[-1] not in allowed_hosts:
                return JSONResponse({"detail": "Origen no permitido"}, status_code=403)
            if request.headers.get("x-kc") != "1":  # cabecera propia: obliga a preflight CORS
                return JSONResponse({"detail": "Falta cabecera X-KC"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"  # revalida siempre: nada de JS viejo tras actualizar
        return response

    # --- Protección de la versión web: solo quien tiene permiso (cookie) o un PC vinculado (permiso, solo /api/sync) ---
    https = s.public_url.startswith("https://")
    web_host = urlsplit(s.public_url).netloc if web else ""
    session_cookie, login_cookie = (("__Host-mai", "__Host-mai-login") if https else ("mai", "mai-login"))

    def set_cookie(resp, name: str, value: str, max_age: int):
        resp.set_cookie(name, value, max_age=max_age, httponly=True, secure=https, samesite="lax", path="/")
        return resp

    async def web_guard(request: Request, call_next):
        path = request.url.path
        if path == "/healthz":
            return JSONResponse({"ok": True, "version": __version__})
        if request.headers.get("host", "").lower() != web_host:
            return JSONResponse({"detail": "Host no permitido"}, status_code=403)
        if path == "/kick/eventos" and request.method == "POST":  # lo protege la firma de Kick
            return await call_next(request)
        if PC_ONLY.match(path):
            return JSONResponse({"detail": "Solo está disponible en la app del PC"}, status_code=403)
        if PUBLIC.match(path):
            pass
        elif path.startswith("/api/sync"):
            kind, _, tok = request.headers.get("authorization", "").partition(" ")
            dev = web.device(tok) if kind == "Bearer" else None
            if not dev:
                return JSONResponse({"detail": "Este PC no está vinculado"}, status_code=401)
            request.state.device = dev
        elif not web.session_ok(request.cookies.get(session_cookie)):
            if path.startswith("/api/") or request.method != "GET":
                return JSONResponse({"detail": "Entra con tu cuenta de Kick"}, status_code=401)
            resp = RedirectResponse("/entrar", 303)
            if path == "/vincular":  # tras entrar, se sigue vinculando el PC
                set_cookie(resp, login_cookie + "-next", request.url.query[:600], 600)
            return resp
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and origin.lower() != s.public_url:
                return JSONResponse({"detail": "Origen no permitido"}, status_code=403)
            if request.headers.get("x-kc") != "1":
                return JSONResponse({"detail": "Falta cabecera X-KC"}, status_code=403)
        response = await call_next(request)
        hd = response.headers
        hd["X-Frame-Options"], hd["X-Content-Type-Options"], hd["Referrer-Policy"] = "DENY", "nosniff", "no-referrer"
        hd["Content-Security-Policy"] = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' "
                                         "'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'")
        if https:
            hd["Strict-Transport-Security"] = "max-age=31536000"
        hd["Cache-Control"] = "no-cache" if path.startswith("/static/") else "no-store"
        return response

    def mgr() -> SessionManager:
        return state["mgr"]

    def kick_sync() -> None:
        """Sube los cambios a Google en segundo plano (si hay cuenta de Google enlazada)."""
        g: GoogleSync | None = state.get("gsync")
        if g and g.linked:
            async def _run():
                try:
                    await g.sync()
                except Exception:  # noqa: BLE001 - queda en g.last_error y se reintenta solo
                    pass
            asyncio.get_running_loop().create_task(_run())
        w: WebSync | None = state.get("wsync")
        if w and w.linked:
            async def _run_web():
                try:
                    await w.sync()
                except Exception:  # noqa: BLE001 - queda en w.last_error y se reintenta solo
                    pass
            asyncio.get_running_loop().create_task(_run_web())

    async def apply_config(account_id: int, cfg: SessionConfig) -> bool:
        """Guarda la configuración; si la cuenta está comentando y cambió de canal, la reinicia."""
        restart = mgr().apply_config(account_id, cfg)
        if restart:
            await mgr().stop(account_id)
            await mgr().start(account_id)
        return restart

    # ---------------- Dónde comentan las cuentas: en el PC o en la web, nunca en los dos ----------------
    def uid_of(account_id: int) -> int | None:
        acc = ctx().db.get_account(account_id)
        return acc.kick_user_id if acc else None

    def running_uids() -> list[int]:
        return [u for i, r in mgr().runners.items() if r.running and (u := uid_of(i))]

    async def start_uids(uids: list[int]) -> None:
        for acc in ctx().db.list_accounts():
            if acc.kick_user_id in uids and ctx().tokens.logged_in(acc.id) and ctx().provider is not None:
                try:
                    await mgr().start(acc.id)
                except (KeyError, ValueError, RuntimeError) as exc:
                    log.warning("No se pudo activar %s: %s", acc.username, exc)

    async def resume_running() -> None:
        """Al reiniciarse el servidor, las cuentas que estaban activas siguen solas."""
        if web.d["place"] == "web":
            await start_uids(web.d["running"])
            n = len(running_uids())
            if n:
                ctx().notify("reinicio", f"La web se ha reiniciado (v{__version__}) y {n} "
                             f"{'cuenta sigue activa' if n == 1 else 'cuentas siguen activas'}.", 600)

    async def web_updates() -> None:
        """La web no se actualiza sola: avisa de que hay una versión nueva que desplegar."""
        upd = state["web_upd"] = Updater(s.update_repo, s.data_dir, BASE_DIR, kind="web", mode="ask")
        await asyncio.sleep(60)
        while True:
            await upd.check(ctx().http, force=True)
            if upd.available:
                ctx().notifier.new_version(upd.release.tag, f"Hay una versión nueva: {upd.release.tag}. La web tiene la "
                                           f"v{__version__}. Abre el panel para ver cómo actualizarla.")
            await asyncio.sleep(6 * 3600)

    async def chat_cleanup() -> None:
        while True:
            await asyncio.sleep(600)
            await ctx().chat.release({r._channel.broadcaster_user_id for r in mgr().runners.values()
                                      if r.running and r._channel and r.cfg.read_chat})

    def web_update_public() -> dict:
        upd: Updater | None = state.get("web_upd")
        ids = [os.environ.get(k, "") for k in ("RAILWAY_PROJECT_ID", "RAILWAY_SERVICE_ID")]
        return {"available": bool(upd and upd.available), "latest": upd.release.tag if upd else "",
                "notes_url": upd.release.url if upd else "",
                "deploy_url": "https://railway.com/project/{}/service/{}".format(*ids) if all(ids) else ""}

    async def to_web() -> None:
        w: WebSync = state["wsync"]
        async with moving:
            running = running_uids()
            await mgr().stop_all()  # primero para el PC: así la web recibe el último permiso de Kick
            try:
                await w.sync()
                await w.set_place("web", running)
            except Exception:
                await start_uids(running)
                raise
        log.info("Las cuentas comentan ahora desde la web")

    async def to_pc() -> None:
        w: WebSync = state["wsync"]
        async with moving:
            running = await w.set_place("pc")
            await w.sync()
            await start_uids(running)
        log.info("Las cuentas comentan ahora desde este PC")

    async def follow_web() -> None:
        """Tras cada consulta a la web: si ella ha tomado el relevo, este PC se para."""
        w: WebSync = state["wsync"]
        if moving.locked():
            return
        if w.taking:
            await to_web()
        elif w.place == "web" and sessions_busy():
            log.info("La web está comentando: se detienen las cuentas de este PC")
            await mgr().stop_all()

    def sessions_busy() -> bool:
        m: SessionManager | None = state.get("mgr")
        return bool(m and any(r.running for r in m.runners.values()))

    def relaunch_cmd() -> list[str]:
        return [sys.executable] if FROZEN else [sys.executable, str(BASE_DIR / "run.py")]

    def apply_update() -> None:
        """Lanza el ayudante y cierra la app para que pueda sustituir los archivos."""
        upd: Updater = state["updater"]
        plan = upd.plan(os.getpid(), relaunch_cmd())
        if upd.kind == "git":
            plan.update(upd.git_pull())
            if plan["old_sha"] == plan["new_sha"]:
                raise UpdateError("Ya tienes la última versión del repositorio")
        upd.start_helper(plan)
        request_exit()

    def reload_ai() -> None:
        cur: Settings = state["ctx"].settings
        new = load_settings(data_dir=cur.data_dir, token_encryption_key=cur.token_encryption_key.get_secret_value())
        try:
            provider, transcriber = _build_ai(new)
        except Exception as exc:  # noqa: BLE001
            log.error("La configuración de IA no es válida: %s", exc)
            provider, transcriber = None, None
        state["ctx"].settings, state["ctx"].provider, state["ctx"].transcriber = new, provider, transcriber

    async def load_prices() -> None:
        """Precios reales de OpenRouter, solo si hay alguna key suya en el pool."""
        cur: Settings = state["ctx"].settings
        entries, _ = ai_pool.load(cur.data_dir, cur.token_encryption_key.get_secret_value())
        if not ai_costs.LIVE_PRICES and any(e["provider"] == "openrouter" for e in entries):
            await ai_costs.load_openrouter_prices(state["ctx"].http)

    async def fix_image_models() -> None:
        """Hasta la v1.4.0 la detección podía elegir un modelo que genera imágenes: se cambia por uno de chat."""
        cur: Settings = state["ctx"].settings
        key = cur.token_encryption_key.get_secret_value()
        for e in ai_pool.load(cur.data_dir, key)[0]:
            if not ai_detect.generates_images(e.get("model", "")):
                continue
            try:
                found = await ai_detect.detect(state["ctx"].http, e.get("key", ""), e["provider"], e.get("base_url", ""))
            except ai_detect.KeyRejected as exc:
                log.warning("No se pudo cambiar el modelo %s: %s", e["model"], exc)
                continue
            entries = ai_pool.load(cur.data_dir, key)[0]
            now = next((x for x in entries if x["id"] == e["id"]), None)
            if not now or now.get("model") != e["model"]:  # cambiado o borrado mientras tanto
                continue
            ai_pool.save(cur.data_dir, key, ai_pool.update(entries, e["id"], {"model": found.model}))
            reload_ai()
            log.info("Modelo %s (genera imágenes) cambiado por %s", e["model"], found.model)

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
        # La versión en las URLs de app.js/style.css obliga al navegador a usar los archivos nuevos tras actualizar
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace("__V__", __version__)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    # ---------------- OAuth ----------------
    @app.get("/login")
    async def login():
        if s.missing_kick():
            return HTMLResponse(_page(
                "Esta copia no puede conectar con Kick",
                "No trae la app de Kick integrada. Descarga MessagesAI.exe desde "
                "github.com/TVALEJO/Messages-AI/releases/latest."), 503)
        return to_kick("add")

    def to_kick(kind: str, scope: str = "", invite: str = ""):
        verifier, challenge = oauth.make_pkce_pair()
        st = secrets.token_urlsafe(24)
        pending_logins.add(st, verifier, kind=kind, invite=invite)
        resp = RedirectResponse(oauth.build_authorize_url(s, st, challenge, scope))
        return set_cookie(resp, login_cookie, st, 600) if web else resp  # la respuesta solo vale en este navegador

    @app.get("/callback")
    async def callback(request: Request, code: str | None = None, error: str | None = None):
        st = request.query_params.get("state")
        if error or not code or not st:
            return HTMLResponse(_page("Login cancelado o inválido", error or "Falta code/state"), 400)
        item = None if web and request.cookies.get(login_cookie) != st else pending_logins.take(st)
        if not item:
            return HTMLResponse(_page("Login caducado", "Vuelve a pulsar 'Conectar cuenta'."), 400)
        verifier, invite = item.verifier, item.meta.get("invite", "")
        if invite and not web.invite_ok(invite):
            return HTMLResponse(web_page("Enlace caducado", "Pide uno nuevo a quien te lo envió."), 400)
        try:
            tok = await oauth.exchange_code(s, ctx().http, code, verifier)
            uid, name = await KickClient.me_with_token(s, ctx().http, tok["access_token"])
        except (oauth.KickAuthError, KickAPIError, httpx.HTTPError) as exc:
            log.error("Fallo en el login: %s", exc)
            return HTMLResponse(_page("Error en el login", str(exc)), 502)
        if item.meta.get("kind") == "owner":  # solo identifica: este permiso no se guarda
            if not web.can_enter(uid, name):
                log.warning("Entrada rechazada en la web: %s (%s)", name, uid)
                return HTMLResponse(web_page(
                    f"«{name}» necesita permiso",
                    f"Entra con la cuenta «{web.owner}» y activa «{name}» en Ajustes, en «Quién puede entrar». "
                    "Después vuelve aquí y pulsa el botón.",
                    "<a class='b kick' href='/entrar/kick'>Volver a intentarlo</a>"), 403)
            query = request.cookies.get(login_cookie + "-next", "")
            resp = RedirectResponse("/vincular?" + query if query else "/", 303)
            resp.delete_cookie(login_cookie + "-next", path="/", secure=https, httponly=True, samesite="lax")
            log.info("Entrada en la web: %s", name)
            return set_cookie(resp, session_cookie, web.new_session(uid), 30 * 86400)
        if invite and not web.use_invite(invite):
            return HTMLResponse(web_page("Enlace caducado", "Pide uno nuevo a quien te lo envió."), 400)
        ctx().db.upsert_account(uid, name, state["cipher"].encrypt_json(tok))
        log.info("Cuenta conectada: %s (%s)", name, uid)
        kick_sync()
        if web:
            if not invite:
                return RedirectResponse("/", 303)
            return HTMLResponse(web_page(f"Cuenta «{name}» conectada", "Listo. Ya puedes cerrar esta pestaña."))
        return HTMLResponse(_page(f"Cuenta '{name}' conectada", "Ya puedes cerrar esta pestaña.", ok=True))

    # ---------------- Versión web: entrar, vincular PCs y enlaces para conectar cuentas ----------------
    def visitor(request: Request) -> int | None:
        return web.session_uid(request.cookies.get(session_cookie))

    def access_public() -> list[dict]:
        """Para el dueño: sus cuentas conectadas, las que ya entran y las que lo han intentado."""
        guests = {int(k): n for k, n in web.d["guests"].items()}
        names = web.asked | guests | {a.kick_user_id: a.username for a in ctx().db.list_accounts()}
        names.pop(web.d.get("owner_id"), None)
        return [{"id": u, "name": n, "on": u in guests, "asked": u in web.asked} for u, n in names.items()]

    if web:
        @app.get("/entrar")
        async def enter(request: Request):
            if web.session_ok(request.cookies.get(session_cookie)):
                return RedirectResponse("/", 303)
            return HTMLResponse(web_page("Messages AI", "Entra con tu cuenta de Kick.",
                                         "<a class='b kick' href='/entrar/kick'>Entrar con Kick</a>"))

        @app.get("/entrar/kick")
        async def enter_kick():
            return to_kick("owner", "user:read")

        @app.post("/kick/eventos")
        async def kick_events(request: Request):
            """Mensajes del chat que manda Kick. Público, pero solo se acepta lo que va firmado por Kick."""
            body = b""
            async for part in request.stream():
                body += part
                if len(body) > 64_000:
                    raise HTTPException(413, "Demasiado grande")
            if not await ctx().chat.receive(request.headers, body):
                raise HTTPException(403, "Firma no válida")
            return {"ok": True}

        @app.post("/api/web/logout")
        async def web_logout(request: Request, everywhere: bool = False):
            web.end_all(visitor(request)) if everywhere else web.end_session(request.cookies.get(session_cookie))
            return {"ok": True}

        @app.put("/api/web/access/{uid}")
        async def web_access(uid: int, body: AccessBody, request: Request):
            """Quién más puede entrar. Solo lo cambia el dueño, y solo con cuentas que Kick ya identificó."""
            if visitor(request) != 0:
                raise HTTPException(403, f"Solo «{web.owner}» puede cambiar quién entra")
            if not body.on:
                web.deny(uid)
                return {"ok": True}
            known = web.asked | {a.kick_user_id: a.username for a in ctx().db.list_accounts()}
            if uid not in known:
                raise HTTPException(404, "Esa cuenta tiene que intentar entrar primero")
            web.allow(uid, known[uid])
            return {"ok": True}

        @app.post("/api/accounts/invite")
        async def invite_account():
            return {"url": f"{s.public_url}/conectar/{web.new_invite()}"}

        @app.get("/conectar/{tok}")
        async def invited(tok: str):
            if not web.invite_ok(tok):
                return HTMLResponse(web_page("Enlace caducado", "Pide uno nuevo a quien te lo envió."), 404)
            return HTMLResponse(web_page(
                "Conecta tu cuenta de Kick",
                f"Es el Messages AI de «{web.owner}». Si aceptas, podrá escribir en chats de Kick con tu cuenta y el "
                "permiso quedará guardado en su servidor. No verá tu contraseña, y puedes quitar el permiso desde Kick.",
                f"<a class='b kick' href='/conectar/{escape(tok)}/kick'>Continuar en Kick</a>"))

        @app.get("/conectar/{tok}/kick")
        async def invited_kick(tok: str):
            if not web.invite_ok(tok):
                return HTMLResponse(web_page("Enlace caducado", "Pide uno nuevo a quien te lo envió."), 404)
            return to_kick("add", invite=tok)

        @app.get("/vincular")
        async def link_pc(port: int, challenge: str, state: str, name: str = "PC"):
            if not 1024 <= port <= 65535:
                raise HTTPException(400, "Enlace no válido")
            return HTMLResponse(link_page(port, challenge, state, name[:40]))

        @app.post("/api/link/approve")
        async def approve_link(body: ApproveLinkBody, request: Request):
            return {"code": web.new_code(body.challenge, body.name, visitor(request) or 0)}

        @app.delete("/api/web/devices/{dev_id}")
        async def drop_device(dev_id: str):
            if not web.drop_device(dev_id):
                raise HTTPException(404, "Ese PC ya no está vinculado")
            return {"ok": True}

        @app.post("/api/web/place")
        async def web_take(body: PlaceBody):
            """«Comentar desde la web»: si el PC está encendido, espera a que él pare y ceda el relevo."""
            if body.place != "web":
                raise HTTPException(400, "Para volver al PC, pulsa el botón en la app de ese PC")
            if web.d["place"] == "pc":
                if web.pc_alive():
                    web.taking = True
                else:
                    web.set_place("web")
                    await start_uids(web.d["running"])
            return web.public(s.public_url)

        # --- Lo que usa la app del PC (con su permiso) ---
        def server_snapshot() -> tuple[dict, str]:
            snap = state["gsync"].snapshot()
            return snap, GoogleSync._hash(snap)

        @app.post("/api/sync/token")
        async def sync_token(body: CodeBody):
            if body.kick_client_id != s.kick_client_id:
                raise HTTPException(400, "el servidor usa otra app de Kick. Pon en él el mismo Client ID y Secret que en el PC")
            tok = web.redeem(body.code, body.verifier)
            if not tok:
                raise HTTPException(400, "el permiso ha caducado. Vuelve a pulsar «Vincular»")
            log.info("PC vinculado")
            return {"token": tok}

        @app.delete("/api/sync/device")
        async def sync_unlink(request: Request):
            web.drop_device(request.state.device["id"])
            return {"ok": True}

        @app.get("/api/sync")
        async def sync_get():
            snap, rev = server_snapshot()
            return {"rev": rev, "snapshot": snap, "fresh": not web.d["synced"], "place": web.d["place"],
                    "taking": web.taking}

        @app.put("/api/sync")
        async def sync_put(body: SyncBody):
            old, rev = server_snapshot()
            if body.base != rev:
                raise HTTPException(409, "cambió algo mientras se sincronizaba")
            new = body.snapshot
            try:
                assert new["format"] == FORMAT and isinstance(new["settings"], dict)
                # Un PC con una versión anterior no conoce los ajustes nuevos: se quedan como están en la web
                have = {a["kick_user_id"]: a["config"] for a in old["accounts"]}
                accounts = {uid: (str(a["username"]), str(a["label"]), dict(a["token"]),
                                  SessionConfig.model_validate({**have.get(uid, {}), **a["config"]}))
                            for a in new["accounts"] for uid in [int(a["kick_user_id"])]}
            except (AssertionError, KeyError, TypeError, ValueError):
                raise HTTPException(422, "datos no válidos. Actualiza la app del PC")
            db, mine = ctx().db, {a.kick_user_id: a for a in ctx().db.list_accounts()}
            for uid, (name, label, tok, cfg) in accounts.items():
                cur = ctx().tokens.stored_token(mine[uid].id) if uid in mine else None
                if cur and _fresh(cur) > _fresh(tok):
                    tok = cur
                acc_id = db.upsert_account(uid, name, state["cipher"].encrypt_json(tok))
                db.set_label(acc_id, label)
                if cfg != db.get_config(acc_id) or uid not in mine:
                    try:
                        await apply_config(acc_id, cfg)
                    except (KeyError, ValueError, RuntimeError) as exc:
                        log.warning("No se pudo reiniciar %s: %s", name, exc)
                if not tok.get("access_token"):  # cerraste su sesión en el PC
                    await mgr().stop(acc_id)
            for uid, acc in mine.items():
                if uid not in accounts:  # la borraste en el PC
                    await mgr().stop(acc.id)
                    mgr().runners.pop(acc.id, None)
                    db.delete_account(acc.id)
                    web.mark(uid, False)
            if new["settings"] != old["settings"]:
                cur_s: Settings = ctx().settings
                user_settings.replace(cur_s.data_dir, cur_s.token_encryption_key.get_secret_value(), new["settings"])
                reload_ai()
            web.d["synced"] = True
            web.save()
            return {"rev": server_snapshot()[1]}

        @app.get("/api/sync/place")
        async def sync_place():
            return {"place": web.d["place"]}

        @app.post("/api/sync/place")
        async def sync_set_place(body: PlaceBody):
            async with moving:
                if body.place == "pc":
                    running = running_uids() if web.d["place"] == "web" else web.d["running"]
                    await mgr().stop_all()
                    web.set_place("pc", running)
                else:
                    already = running_uids()
                    web.set_place("web", already + (body.running or []))
                    await start_uids([u for u in web.d["running"] if u not in already])
            return {"running": web.d["running"]}

    # ---------------- App del PC: vincularla con tu web ----------------
    if not web:
        def wsync() -> WebSync:
            w: WebSync = state["wsync"]
            if not w.linked:
                raise HTTPException(400, "Primero vincula este PC con tu web")
            return w

        async def web_call(coro):
            try:
                return await coro
            except (google.GoogleError, httpx.HTTPError, KeyError, ValueError) as exc:
                raise HTTPException(502, str(exc) or "No se pudo conectar con la web")

        @app.post("/api/web/link")
        async def web_link(body: WebLinkBody):
            raw = body.url.strip()
            try:
                url = check_public_url(raw if "://" in raw else "https://" + raw)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            verifier, challenge = oauth.make_pkce_pair()
            st = secrets.token_urlsafe(24)
            pending_logins.add("w:" + st, verifier, url=url)
            return {"url": WebSync.link_url(url, s.port, challenge, st, socket.gethostname())}

        @app.get("/sync/callback")
        async def web_linked(request: Request, code: str = ""):
            item = pending_logins.take("w:" + request.query_params.get("state", ""))
            if not item or not code:
                return HTMLResponse(_page("Enlace caducado", "Vuelve a pulsar «Vincular» en Sincronización."), 400)
            try:
                await state["wsync"].link(code, item.verifier, item.meta["url"])
                await to_web()
            except (google.GoogleError, httpx.HTTPError, KeyError, ValueError) as exc:
                log.error("No se pudo vincular con la web: %s", exc)
                return HTMLResponse(_page("No se pudo vincular", str(exc) or "La web no responde"), 502)
            return HTMLResponse(_page("PC vinculado con tu web", "Tus cuentas, API keys y ajustes ya están en la web, "
                                      "y desde ahora comentan allí. Puedes apagar este PC.", ok=True))

        @app.post("/api/web/sync")
        async def web_sync_now():
            await web_call(wsync().sync())
            return wsync().public()

        @app.post("/api/web/place")
        async def web_place(body: PlaceBody):
            w = wsync()
            await web_call(to_web() if body.place == "web" else to_pc())
            return w.public()

        @app.post("/api/web/unlink")
        async def web_unlink():
            await state["wsync"].unlink()
            return {"ok": True}

    # ---------------- Google (sincronizar entre PCs) ----------------
    @app.get("/google/login")
    async def google_login():
        g: GoogleSync = state["gsync"]
        if not g.available:
            return HTMLResponse(_page("Login con Google no disponible",
                                      "Esta copia no trae el login con Google integrado."), 503)
        verifier, challenge = oauth.make_pkce_pair()
        st = secrets.token_urlsafe(24)
        pending_logins.add("g:" + st, verifier)
        return RedirectResponse(google.authorize_url(g.client_id, g.redirect_uri, st, challenge))

    @app.get("/google/callback")
    async def google_callback(request: Request, code: str | None = None, error: str | None = None):
        st = request.query_params.get("state")
        if error or not code or not st:
            return HTMLResponse(_page("Login con Google cancelado", error or "Falta code/state"), 400)
        verifier = pending_logins.pop("g:" + st)
        if not verifier:
            return HTMLResponse(_page("Login caducado", "Vuelve a pulsar 'Entrar con Google'."), 400)
        try:
            email = await state["gsync"].link(code, verifier)
        except (google.GoogleError, httpx.HTTPError, ValueError, KeyError) as exc:
            log.error("Fallo en el login con Google: %s", exc)
            return HTMLResponse(_page("Error con Google", str(exc)), 502)
        log.info("Google enlazado: %s", email)
        return HTMLResponse(_page(f"Sincronizado con {email}",
                                  "Tus cuentas, ajustes y API keys se guardan en tu Google Drive (carpeta privada "
                                  "de la app). En otro PC entra con la misma cuenta de Google y lo tendrás todo.",
                                  ok=True, home=f"http://localhost:{s.port}/"))

    @app.post("/api/google/sync")
    async def google_sync_now():
        g: GoogleSync = state["gsync"]
        if not g.linked:
            raise HTTPException(400, "Primero entra con Google")
        try:
            await g.sync()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"No se pudo sincronizar: {exc}")
        return g.public()

    @app.post("/api/google/logout")
    async def google_logout():
        await state["gsync"].unlink()
        return {"ok": True}

    # ---------------- API ----------------
    @app.get("/api/status")
    async def status(request: Request):
        snap = mgr().snapshot()
        snap["version"] = __version__
        snap["update"] = state["updater"].public() if s.update_check else None
        snap["setup"] = setup_state()
        snap["notify"] = ctx().notifier.public()
        snap["chat"] = ctx().chat.public() if web else None
        snap["web_update"] = web_update_public() if web else None
        snap["google"] = state["gsync"].public()
        snap["web"] = web.public(s.public_url) if web else state["wsync"].public()
        if web:
            snap["web"]["access"] = access_public() if visitor(request) == 0 else None
        p = ctx().provider
        snap["pool"] = {"size": p.size if isinstance(p, ai_pool.PooledProvider) else (1 if p else 0),
                        "auto": p.auto if isinstance(p, ai_pool.PooledProvider) else False}
        return snap

    def setup_state() -> dict:
        cur: Settings = ctx().settings
        return {
            "kick_ready": not s.missing_kick(),
            "ai_ready": ctx().provider is not None,
            "missing_ai": cur.missing_ai(),
            "ai": {
                "provider": cur.ai_provider, "model": cur.ai_model, "base_url": cur.ai_base_url,
                "has_key": bool(cur.ai_api_key.get_secret_value() or cur.resolved_ai_key()),
                "transcriber": cur.transcriber,
                "has_transcribe_key": bool(cur.resolved_transcribe_key()),
            },
        }

    @app.get("/api/setup")
    async def get_setup():
        out = setup_state()
        out["providers"] = [{"name": "anthropic", "label": "Anthropic (Claude)", "local": False,
                             "default_model": s.anthropic_model}] + [
            {"name": p.name, "label": p.label, "local": p.local, "default_model": ""}
            for p in PRESETS.values()]
        out["transcribers"] = [{"name": "auto", "label": "Automático (recomendado)"},
                               {"name": "local", "label": "Whisper en tu PC (gratis)" if not web else
                                "Whisper en el servidor (gratis)" if s.local_whisper else "Whisper local (aquí no cabe: sin audio)"},
                               {"name": "none", "label": "Sin audio (solo imagen)"}] + [
            {"name": p.name, "label": p.label} for p in PRESETS.values() if p.transcription]
        return out

    @app.post("/api/setup/detect")
    async def setup_detect(body: DetectBody):
        """Al pegar la key: adivina el proveedor, comprueba la key y propone un modelo."""
        key = body.api_key.strip()
        provider = body.provider.strip() or None
        if not key and provider:  # sin key nueva: la guardada (o la fija de Ollama/LM Studio)
            cur: Settings = ctx().settings
            if cur.ai_provider == provider:
                key = cur.resolved_ai_key()
        if not key and not provider:
            raise HTTPException(400, "Pega una API key")
        try:
            found = await ai_detect.detect(ctx().http, key, provider, body.base_url.strip())
        except ai_detect.KeyRejected as exc:
            log.info("Key no reconocida (%s)", exc)
            msg = ("No pude conectar con ese proveedor" if provider and PRESETS.get(provider, None)
                   and PRESETS[provider].local else "No reconozco esta API key o no es válida")
            raise HTTPException(400, msg)
        return found.public()

    @app.put("/api/setup/ai")
    async def put_setup_ai(body: AISetupBody):
        cur: Settings = ctx().settings
        key = cur.token_encryption_key.get_secret_value()
        stored = user_settings.load(cur.data_dir, key)
        values = {
            "ai_provider": body.provider.strip(), "ai_model": body.model.strip(),
            "ai_base_url": body.base_url.strip(), "transcriber": body.transcriber.strip(),
            "ai_api_key": body.api_key.strip() or (stored.get("ai_api_key") if stored.get("ai_provider") == body.provider else ""),
            "transcribe_api_key": body.transcribe_api_key.strip() or stored.get("transcribe_api_key", ""),
        }
        try:
            new = Settings(**{k: v for k, v in values.items() if v or k in ("ai_model", "ai_base_url")},
                           data_dir=cur.data_dir, token_encryption_key=key)
        except ValidationError as exc:
            raise HTTPException(422, "; ".join(str(e["msg"]) for e in exc.errors()))
        missing = new.missing_ai()
        if missing:
            raise HTTPException(400, "Falta: " + ", ".join(missing))
        try:
            provider, transcriber = build_provider(new), build_transcriber(new)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, f"No se pudo preparar la IA: {exc}")
        user_settings.save(cur.data_dir, key, values)
        # La key de este formulario entra en el pool como principal (o se actualiza si ya estaba)
        entries, auto = ai_pool.load(cur.data_dir, key)
        dup = ai_pool.find_duplicate(entries, values["ai_provider"], values["ai_api_key"], values["ai_base_url"])
        if dup:
            entries = ai_pool.update(entries, dup["id"], {"model": values["ai_model"], "enabled": True, "primary": True})
        else:
            entries = [ai_pool.new_entry(values["ai_provider"], values["ai_api_key"], values["ai_model"],
                                         values["ai_base_url"])] + entries
        ai_pool.save(cur.data_dir, key, entries)
        # Mismos ajustes de Kick/puerto; solo cambia la IA. Las sesiones activas la usan en su próximo ciclo.
        reload_ai()
        kick_sync()
        log.info("IA configurada desde el panel: %s · %s", getattr(provider, "label", new.ai_provider), provider.model)
        return {"ok": True, "provider": getattr(provider, "label", new.ai_provider), "model": provider.model}

    # ---------------- Gestor de APIs (pool) ----------------
    def pool_state() -> tuple[list[dict], bool, str]:
        cur: Settings = ctx().settings
        key = cur.token_encryption_key.get_secret_value()
        entries, auto = ai_pool.load(cur.data_dir, key)
        return entries, auto, key

    def pool_public() -> dict:
        entries, auto, _ = pool_state()
        p = ctx().provider
        current = p.current.entry["id"] if isinstance(p, ai_pool.PooledProvider) else None
        out = ai_pool.public(entries, auto, current)
        out["ai_ready"] = p is not None
        return out

    def pool_save(entries: list[dict], auto: bool | None = None) -> dict:
        cur: Settings = ctx().settings
        ai_pool.save(cur.data_dir, cur.token_encryption_key.get_secret_value(), entries, auto)
        reload_ai()
        kick_sync()
        return pool_public()

    @app.get("/api/ai/pool")
    async def get_pool():
        return pool_public()

    @app.post("/api/ai/pool")
    async def add_to_pool(body: PoolAddBody):
        entries, _, _ = pool_state()
        key, provider, base_url = body.api_key.strip(), body.provider.strip(), body.base_url.strip()
        if not key and not (provider and PRESETS.get(provider) and PRESETS[provider].local):
            raise HTTPException(400, "Pega una API key")
        # Comprobación inmediata, antes de llamar al proveedor
        if key and ai_pool.find_duplicate(entries, provider or "?", key, base_url):
            raise HTTPException(409, "Esta API ya existe en el pool")
        try:
            found = await ai_detect.detect(ctx().http, key, provider or None, base_url)
        except ai_detect.KeyRejected as exc:
            log.info("Key no reconocida (%s)", exc)
            raise HTTPException(400, "No reconozco esta API key o no es válida")
        entry = ai_pool.new_entry(found.provider, key, body.model.strip() or found.model, base_url, body.label)
        try:
            entries = ai_pool.add(entries, entry)
        except ai_pool.DuplicateKey as exc:
            raise HTTPException(409, str(exc))
        except ai_pool.PoolError as exc:
            raise HTTPException(400, str(exc))
        es = ai_pool.entry_settings(ctx().settings, entry)
        if es.missing_ai():
            raise HTTPException(400, "Falta: " + ", ".join(es.missing_ai()))
        try:
            build_provider(es)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, f"No se pudo preparar la IA: {exc}")
        out = pool_save(entries)
        await load_prices()
        log.info("Key añadida al pool: %s · %s", found.label, entry["model"])
        out.update(added=entry["id"], provider_label=found.label, model=entry["model"], models=found.models)
        return out

    @app.patch("/api/ai/pool/{entry_id}")
    async def edit_pool_entry(entry_id: str, body: PoolEditBody):
        entries, _, _ = pool_state()
        try:
            entries = ai_pool.update(entries, entry_id, body.model_dump())
        except KeyError as exc:
            raise HTTPException(404, str(exc).strip("'\""))
        return pool_save(entries)

    @app.delete("/api/ai/pool/{entry_id}")
    async def delete_pool_entry(entry_id: str):
        entries, _, _ = pool_state()
        try:
            entries = ai_pool.remove(entries, entry_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc).strip("'\""))
        return pool_save(entries)

    @app.put("/api/ai/pool/settings")
    async def pool_settings(body: PoolSettingsBody):
        entries, _, _ = pool_state()
        return pool_save(entries, body.auto)

    @app.get("/api/ai/pool/{entry_id}/models")
    async def pool_entry_models(entry_id: str):
        entries, _, _ = pool_state()
        e = next((x for x in entries if x["id"] == entry_id), None)
        if not e:
            raise HTTPException(404, "Esa key no está en el pool")
        try:
            found = await ai_detect.detect(ctx().http, e.get("key", ""), e["provider"], e.get("base_url", ""))
        except ai_detect.KeyRejected:
            raise HTTPException(400, "El proveedor ya no acepta esta key")
        return {"models": found.models, "suggested": found.model}

    @app.put("/api/setup/transcriber")
    async def put_transcriber(body: TranscriberBody):
        allowed = {"auto", "local", "none"} | {p.name for p in PRESETS.values() if p.transcription}
        if body.transcriber not in allowed:
            raise HTTPException(400, "Opción de audio desconocida")
        cur: Settings = ctx().settings
        values = {"transcriber": body.transcriber}
        if body.transcribe_api_key.strip():
            values["transcribe_api_key"] = body.transcribe_api_key.strip()
        user_settings.save(cur.data_dir, cur.token_encryption_key.get_secret_value(), values)
        reload_ai()
        kick_sync()
        st = setup_state()
        if not st["ai_ready"] and st["missing_ai"]:
            st["warning"] = "Falta: " + ", ".join(st["missing_ai"])
        return st

    def updater() -> Updater:
        if not s.update_check:
            raise HTTPException(400, "Las actualizaciones están desactivadas (UPDATE_CHECK=false)")
        return state["updater"]

    @app.post("/api/update/check")
    async def update_check():
        """Botón «Buscar actualizaciones»: consulta ahora aunque el modo sea Desactivado."""
        return await updater().check(ctx().http, force=True)

    @app.post("/api/update/download")
    async def update_download():
        upd = updater()
        try:
            if upd.kind == "git":
                raise UpdateError("Esta copia es un clon de git: pulsa «Actualizar ahora» para hacer git pull")
            if not upd.available:
                raise UpdateError("No hay ninguna versión nueva")
        except UpdateError as exc:
            raise HTTPException(400, str(exc))
        asyncio.get_running_loop().create_task(upd.download(ctx().http))  # el progreso se ve en /api/status
        return {"ok": True}

    @app.post("/api/update/apply")
    async def update_apply(body: ApplyBody | None = None):
        upd = updater()
        if not upd.available:
            raise HTTPException(400, "No hay ninguna versión nueva")
        if upd.kind != "git" and upd.phase != "ready":
            raise HTTPException(400, "Primero hay que descargar la actualización")
        if sessions_busy():
            if not (body and body.stop_sessions):
                raise HTTPException(409, "Hay sesiones activas. Detenlas o confirma para detenerlas y actualizar.")
            await mgr().stop_all()
        try:
            apply_update()
        except UpdateError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True}

    @app.put("/api/settings/update")
    async def put_update_settings(body: UpdateSettingsBody):
        upd = updater()
        cur: Settings = ctx().settings
        values = {"update_mode": body.mode, "update_beta": body.beta, "update_interval_hours": body.interval_hours}
        user_settings.save(cur.data_dir, cur.token_encryption_key.get_secret_value(), values)
        upd.configure(body.mode, body.beta, body.interval_hours)
        kick_sync()
        return upd.public()

    @app.put("/api/accounts/{account_id}/config")
    async def put_config(account_id: int, request: Request):
        if not ctx().db.get_account(account_id):
            raise HTTPException(404, "Cuenta no encontrada")
        try:
            cfg = SessionConfig.model_validate(await request.json())
        except ValidationError as exc:
            raise HTTPException(422, "; ".join(str(e["msg"]) for e in exc.errors()))
        restart = await guard(apply_config(account_id, cfg))
        kick_sync()
        return {"ok": True, "restarted": restart, "channel_slug": cfg.channel_slug}

    @app.put("/api/accounts/{account_id}/label")
    async def put_label(account_id: int, body: LabelBody):
        ctx().db.set_label(account_id, body.label)
        kick_sync()
        return {"ok": True}

    async def _revoke(account_id: int) -> None:
        try:
            tok = ctx().tokens.stored_token(account_id)
        except ValueError:
            tok = None
        if tok and tok.get("access_token"):
            try:
                await oauth.revoke(s, ctx().http, tok.get("refresh_token") or tok["access_token"],
                                   "refresh_token" if tok.get("refresh_token") else "access_token")
            except httpx.HTTPError as exc:
                log.warning("No se pudo revocar el token: %s", exc)

    @app.post("/api/accounts/login-private")
    async def login_private():
        """Añadir otra cuenta o volver a entrar: abre el login de Kick en una ventana privada."""
        if s.missing_kick():
            raise HTTPException(503, "Esta copia no trae la conexión con Kick integrada")
        browser = open_private(f"http://localhost:{s.port}/login")
        return {"opened": bool(browser), "browser": browser or "", "url": f"http://localhost:{s.port}/login"}

    @app.post("/api/accounts/{account_id}/logout")
    async def logout(account_id: int):
        if not ctx().db.get_account(account_id):
            raise HTTPException(404, "Cuenta no encontrada")
        await mgr().stop(account_id)
        await _revoke(account_id)
        ctx().tokens.clear(account_id)
        log.info("Sesión cerrada en la cuenta %s", account_id)
        kick_sync()
        return {"ok": True}

    @app.delete("/api/accounts/{account_id}")
    async def delete_account(account_id: int):
        await mgr().stop(account_id)
        await _revoke(account_id)
        if web and (uid := uid_of(account_id)):
            web.mark(uid, False)
        ctx().db.delete_account(account_id)
        mgr().runners.pop(account_id, None)
        # Con la cuenta se va también la sesión de Kick guardada en su navegador propio
        shutil.rmtree(s.data_dir / "navegador" / str(account_id), ignore_errors=True)
        kick_sync()
        return {"ok": True}

    # ---------------- Avisos por Discord ----------------
    @app.put("/api/notify")
    async def put_notify(body: NotifyBody):
        """Solo se guarda si el mensaje de prueba llega. El token nunca se devuelve al panel."""
        n: Notifier = ctx().notifier
        secret = body.secret.strip()
        if not secret and (n.d.get("kind") == "webhook") == (body.kind == "webhook"):
            secret = n.d.get("secret", "")
        try:
            d = n.check(body.kind, body.target, secret)
            await n.send("Avisos activados. Aquí te diré si una cuenta se desconecta, si Kick la rechaza, si se acaba "
                         "el presupuesto o si la IA falla.", d)
        except NotifyError as exc:
            raise HTTPException(400, str(exc))
        n.save(d)
        return n.public()

    @app.post("/api/notify/test")
    async def test_notify():
        n: Notifier = ctx().notifier
        if not n.d.get("secret"):
            raise HTTPException(400, "Primero configura los avisos")
        try:
            await n.send("Mensaje de prueba.")
        except NotifyError as exc:
            raise HTTPException(400, str(exc))
        return n.public()

    @app.delete("/api/notify")
    async def delete_notify():
        ctx().notifier.clear()
        return ctx().notifier.public()

    # ---------------- Copia de seguridad ----------------
    @app.post("/api/backup")
    async def make_backup(body: BackupBody):
        data = state["gsync"].snapshot()
        ids = {a.kick_user_id: a.id for a in ctx().db.list_accounts()}
        for a in data["accounts"]:
            a["vault"] = [e for e in vault_items(ids[a["kick_user_id"]]).values() if not e.get("broken")]
        data["notify"] = ctx().notifier.d
        try:
            raw = await asyncio.to_thread(backup.pack, data, body.password)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return Response(raw, media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.post("/api/backup/restore")
    async def restore_backup(body: RestoreBody):
        """Suma lo de la copia a lo que hay: no borra cuentas, y de cada permiso de Kick vale el más reciente."""
        try:
            data = await asyncio.to_thread(backup.unpack, body.data, body.password)
            accounts = [(int(a["kick_user_id"]), str(a["username"]), str(a["label"]), dict(a["token"]),
                         SessionConfig.model_validate(a["config"]), [dict(e) for e in a["vault"]])
                        for a in data["accounts"]]
            saved = dict(data["settings"])
        except (KeyError, TypeError) as exc:
            raise HTTPException(400, "Esa copia no se puede leer con esta versión") from exc
        except ValueError as exc:
            raise HTTPException(400, "Esa copia no se puede leer con esta versión"
                                if isinstance(exc, ValidationError) else str(exc))
        db, cipher = ctx().db, state["cipher"]
        mine = {a.kick_user_id: a.id for a in db.list_accounts()}
        for uid, name, label, tok, cfg, vault in accounts:
            if uid in mine:
                try:
                    cur = ctx().tokens.stored_token(mine[uid])
                except ValueError:
                    cur = None
                if cur and _fresh(cur) > _fresh(tok):
                    tok = cur
            acc_id = db.upsert_account(uid, name, cipher.encrypt_json(tok))
            db.set_label(acc_id, label)
            try:
                await apply_config(acc_id, cfg)
            except (KeyError, ValueError, RuntimeError) as exc:
                log.warning("No se pudo reiniciar %s: %s", name, exc)
            have = [{k: e.get(k, "") for k in ("title", "user", "secret", "note")} for e in vault_items(acc_id).values()]
            for e in vault:
                e = {k: str(e.get(k, "")) for k in ("title", "user", "secret", "note")}
                if e not in have and len(have) < 50:
                    db.vault_save(acc_id, cipher.encrypt_json(e))
                    have.append(e)
        cur_s: Settings = ctx().settings
        key = cur_s.token_encryption_key.get_secret_value()
        user_settings.replace(cur_s.data_dir, key, ai_pool.merge_settings(saved, user_settings.load(cur_s.data_dir, key)))
        reload_ai()
        n: Notifier = ctx().notifier
        old = data.get("notify") or {}
        if old.get("secret") and not n.d.get("secret"):
            try:
                n.save(n.check(old["kind"], old["target"], old["secret"]))
            except (NotifyError, KeyError):
                pass
        kick_sync()
        log.info("Copia de seguridad restaurada: %s cuentas", len(accounts))
        return {"accounts": len(accounts)}

    # ---------------- Cajón de claves (cifrado en la base de datos; no se sincroniza ni se registra) ----------------
    def vault_items(account_id: int) -> dict[int, dict]:
        if not ctx().db.get_account(account_id):
            raise HTTPException(404, "Cuenta no encontrada")
        out = {}
        for i, blob in ctx().db.vault_list(account_id):
            try:
                out[i] = state["cipher"].decrypt_json(blob)
            except ValueError:
                out[i] = {"title": "No se puede leer", "note": "Se guardó con otra clave local", "broken": True}
        return out

    def vault_item(account_id: int, item_id: int) -> dict:
        item = vault_items(account_id).get(item_id)
        if item is None:
            raise HTTPException(404, "Esa clave ya no está en el cajón")
        return item

    @app.get("/api/accounts/{account_id}/vault")
    async def get_vault(account_id: int):
        """La lista nunca lleva las contraseñas: se piden una a una al copiar o ver."""
        return [{"id": i, "title": e.get("title", ""), "user": e.get("user", ""), "note": e.get("note", ""),
                 "has_secret": bool(e.get("secret")), "broken": e.get("broken", False)}
                for i, e in vault_items(account_id).items()]

    @app.post("/api/accounts/{account_id}/vault")
    async def add_vault(account_id: int, body: VaultBody):
        items = vault_items(account_id)
        if not (body.user.strip() or body.secret):
            raise HTTPException(400, "Escribe al menos el correo o la clave")
        if len(items) >= 50:
            raise HTTPException(400, "El cajón admite como máximo 50 entradas por cuenta")
        data = {"title": body.title.strip(), "user": body.user.strip(), "secret": body.secret or "", "note": body.note.strip()}
        return {"id": ctx().db.vault_save(account_id, state["cipher"].encrypt_json(data))}

    @app.put("/api/accounts/{account_id}/vault/{item_id}")
    async def edit_vault(account_id: int, item_id: int, body: VaultBody):
        old = vault_item(account_id, item_id)
        if old.get("broken"):
            raise HTTPException(400, "Esta entrada no se puede leer: bórrala y créala de nuevo")
        data = {"title": body.title.strip(), "user": body.user.strip(), "note": body.note.strip(),
                "secret": old.get("secret", "") if body.secret is None else body.secret}
        if not (data["user"] or data["secret"]):
            raise HTTPException(400, "Escribe al menos el correo o la clave")
        ctx().db.vault_save(account_id, state["cipher"].encrypt_json(data), item_id)
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/vault/{item_id}/reveal")
    async def reveal_vault(account_id: int, item_id: int):
        return JSONResponse({"secret": vault_item(account_id, item_id).get("secret", "")},
                            headers={"Cache-Control": "no-store"})

    @app.delete("/api/accounts/{account_id}/vault/{item_id}")
    async def delete_vault(account_id: int, item_id: int):
        if not ctx().db.vault_delete(account_id, item_id):
            raise HTTPException(404, "Esa clave ya no está en el cajón")
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/open-channel")
    async def open_channel(account_id: int):
        """Seguir y regalar no existen en la API de Kick: se abre el canal para que lo haga el usuario."""
        if not ctx().db.get_account(account_id):
            raise HTTPException(404, "Cuenta no encontrada")
        slug = ctx().db.get_config(account_id).channel_slug
        if not slug:
            raise HTTPException(400, "Pon primero el canal de esta cuenta y guarda")
        url = f"https://kick.com/{slug}"
        profile = s.data_dir / "navegador" / str(account_id)
        if web:  # el navegador es el tuyo, no el del servidor
            return {"opened": False, "browser": "", "url": url, "first_time": False}
        first = not profile.exists()
        name = await asyncio.to_thread(open_profile, url, profile)
        return {"opened": bool(name), "browser": name, "url": url, "first_time": first}

    @app.post("/api/accounts/{account_id}/start")
    async def start(account_id: int):
        if ctx().provider is None:
            raise HTTPException(400, "Primero pega tu API key en «Inteligencia artificial».")
        if not ctx().tokens.logged_in(account_id):
            raise HTTPException(400, "La sesión de esta cuenta está cerrada. Pulsa «Volver a entrar».")
        place = web.d["place"] if web else await state["wsync"].check_place()
        if place == "pc" and web:
            raise HTTPException(400, "Tus cuentas comentan ahora desde el PC. Cámbialo en «Sincronización».")
        if place == "web" and not web:
            raise HTTPException(400, "Tus cuentas comentan ahora desde la web. Cámbialo en «Sincronización».")
        await guard(mgr().start(account_id))
        if web and (uid := uid_of(account_id)):
            web.mark(uid, True)
        return {"ok": True}

    @app.post("/api/accounts/{account_id}/stop")
    async def stop(account_id: int):
        await mgr().stop(account_id)
        if web and (uid := uid_of(account_id)):
            web.mark(uid, False)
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

    @app.get("/api/accounts/{account_id}/summary")
    async def account_summary(account_id: int, days: int = 7):
        if not ctx().db.get_account(account_id):
            raise HTTPException(404, "Cuenta no encontrada")
        return ctx().db.summary(account_id, time.time() - min(max(days, 1), 7) * 86400)

    @app.post("/api/exit")
    async def exit_app():
        """Cierra la app desde el panel (el .exe no tiene ventana). El cierre detiene las sesiones."""
        log.info("Cierre pedido desde el panel")
        asyncio.get_running_loop().call_later(0.3, request_exit)
        return {"ok": True}

    @app.post("/api/panic")
    async def panic():
        await mgr().panic()
        if web:
            web.set_place(web.d["place"], [])
        return {"ok": True}

    @app.post("/api/panic/clear")
    async def clear_panic():
        mgr().clear_panic()
        return {"ok": True}

    return app


def _page(title: str, body: str, ok: bool = False, home: str = "/") -> str:
    color = "#53fc18" if ok else "#ff5c5c"
    return (f"<!doctype html><meta charset=utf-8><title>{escape(title)}</title>"
            f"<body style='font-family:system-ui;background:#111;color:#eee;padding:40px'>"
            f"<h2 style='color:{color}'>{escape(title)}</h2><p>{escape(body)}</p>"
            f"<p><a style='color:#53fc18' href='{escape(home)}'>Volver al panel</a></p>")


_server: uvicorn.Server | None = None


def request_exit() -> None:
    """Cierra el servidor con orden (lo usa la actualización)."""
    if _server is not None:
        _server.should_exit = True
    else:
        log.info("Cierre solicitado (sin servidor en marcha)")


def run() -> None:
    global _server
    s = get_settings()
    setup_logging(s.log_level, s.data_dir)
    if os.environ.get("RAILWAY_ENVIRONMENT_NAME"):
        if not s.web_mode:
            raise SystemExit("Falta la dirección pública: en Railway, Settings > Networking > Generate Domain")
        if not os.environ.get("RAILWAY_VOLUME_MOUNT_PATH"):
            raise SystemExit("Falta el disco: en Railway añade un volumen montado en /data, o se perdería todo al reiniciar")
    if s.web_mode:
        if s.missing_kick() or not s.web_owner.strip():
            raise SystemExit("La versión web necesita WEB_OWNER (tu usuario de Kick), KICK_CLIENT_ID y KICK_CLIENT_SECRET")
    elif s.host not in ("127.0.0.1", "localhost"):
        raise SystemExit("Por seguridad, HOST debe ser 127.0.0.1 o localhost")
    if not s.web_mode and os.environ.get("MESSAGESAI_NO_BROWSER") != "1":  # p. ej. al arrancar con Windows
        try:
            webbrowser.open(f"http://localhost:{s.port}/")
        except Exception:  # noqa: BLE001
            pass
    _server = uvicorn.Server(uvicorn.Config(create_app(s), host=s.host, port=s.port, log_level="warning"))
    lifecycle.started(s.data_dir)
    try:
        _server.run()
    finally:
        lifecycle.stopped(s.data_dir)


if __name__ == "__main__":
    run()
