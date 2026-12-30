"""Modo web: la misma app en un servidor, accesible desde el móvil (PUBLIC_URL en el entorno).

- Entran la cuenta de Kick dueña (WEB_OWNER) y las que ella permita, siempre por su user_id: así
  nadie puede entrar si algún día ese nombre de usuario pasa a otra persona.
- La app del PC se vincula como en OAuth con PKCE: el dueño lo autoriza desde la web y el código
  solo se entrega en el localhost de su propio PC. El permiso de ese PC solo vale para /api/sync.
- En disco se guardan huellas (SHA-256) de las sesiones y permisos, nunca su valor.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

SESSION_DAYS = 30
CODE_TTL = 300
INVITE_TTL = 30 * 60
ASKED_MAX = 5
DEVICE_ALIVE = 90  # segundos sin noticias del PC para darlo por apagado


def h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def challenge_of(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def check_public_url(url: str) -> str:
    """Normaliza PUBLIC_URL. Solo https; http se admite únicamente en localhost (pruebas)."""
    u = urlsplit(url.strip())
    if not u.hostname or u.username or u.path not in ("", "/") or u.query or u.fragment:
        raise ValueError("La dirección de la web debe ser solo el dominio, por ejemplo https://mi-web.com")
    if u.scheme != "https" and not (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1")):
        raise ValueError("La dirección de la web debe empezar por https://")
    return f"{u.scheme}://{u.netloc.lower()}"


class WebState:
    """Sesiones del navegador, PCs vinculados y dónde comentan las cuentas (data/web.json)."""

    def __init__(self, data_dir: Path, owner: str) -> None:
        self.path = data_dir / "web.json"
        self.owner = owner.strip().lstrip("@").lower()
        try:
            self.d: dict = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.d = {}
        if self.d.get("owner") != self.owner:  # dueño nuevo: fuera las sesiones y permisos anteriores
            self.d = {**self.d, "owner": self.owner, "owner_id": None, "sessions": {}, "devices": {}, "guests": {}, "who": {}}
        for k, v in (("sessions", {}), ("guests", {}), ("who", {}), ("devices", {}), ("place", "web"), ("running", []), ("synced", False)):
            self.d.setdefault(k, v)
        self.taking = False               # la web ha pedido comentar y espera a que el PC pare
        self._codes: dict[str, tuple[str, str, float, int]] = {}   # código -> (challenge, nombre, caduca, quién)
        self.asked: dict[int, str] = {}   # últimas cuentas que intentaron entrar sin permiso
        self._invites: dict[str, float] = {}

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---------------- dueño y sesiones ----------------
    def is_owner(self, uid: int, name: str) -> bool:
        if not self.owner:
            return False
        if self.d.get("owner_id"):
            return uid == self.d["owner_id"]
        if name.strip().lower() != self.owner:
            return False
        self.d["owner_id"] = uid
        self.save()
        return True

    def can_enter(self, uid: int, name: str) -> bool:
        if self.is_owner(uid, name) or str(uid) in self.d["guests"]:
            return True
        self.asked.pop(uid, None)
        self.asked[uid] = name[:40]
        while len(self.asked) > ASKED_MAX:
            self.asked.pop(next(iter(self.asked)))
        return False

    def allow(self, uid: int, name: str) -> None:
        self.asked.pop(uid, None)
        if uid != self.d.get("owner_id"):
            self.d["guests"][str(uid)] = name
            self.save()

    def deny(self, uid: int) -> None:
        """Quita el permiso y, al momento, sus sesiones abiertas y los PC que vinculó."""
        self.d["guests"].pop(str(uid), None)
        self._codes = {k: v for k, v in self._codes.items() if v[3] != uid}
        self.d["devices"] = {k: v for k, v in self.d["devices"].items() if v.get("by", 0) != uid}
        self.end_all(uid)

    def new_session(self, uid: int = 0) -> str:
        """`uid` es 0 para el dueño (también en las sesiones guardadas antes de que hubiera permisos)."""
        tok, now = secrets.token_urlsafe(32), time.time()
        self.d["sessions"] = {k: t for k, t in self.d["sessions"].items() if t > now}
        self.d["sessions"][h(tok)] = now + SESSION_DAYS * 86400
        if uid and uid != self.d.get("owner_id"):
            self.d["who"][h(tok)] = uid
        self.d["who"] = {k: u for k, u in self.d["who"].items() if k in self.d["sessions"]}
        self.save()
        return tok

    def session_uid(self, tok: str | None) -> int | None:
        """Quién hay detrás de la cookie: 0 el dueño, su user_id si es otra cuenta, None si no vale."""
        if not tok or self.d["sessions"].get(h(tok), 0) <= time.time():
            return None
        uid = self.d["who"].get(h(tok), 0)
        return uid if not uid or str(uid) in self.d["guests"] else None

    def session_ok(self, tok: str | None) -> bool:
        return self.session_uid(tok) is not None

    def end_session(self, tok: str | None) -> None:
        if tok and self.d["sessions"].pop(h(tok), None):
            self.save()

    def end_all(self, uid: int = 0) -> None:
        """El dueño cierra todas las sesiones; otra cuenta, solo las suyas."""
        who = self.d["who"]
        self.d["sessions"] = {k: t for k, t in self.d["sessions"].items() if uid and who.get(k) != uid}
        self.d["who"] = {k: u for k, u in who.items() if k in self.d["sessions"]}
        self.save()

    # ---------------- PCs vinculados ----------------
    def new_code(self, challenge: str, name: str, uid: int = 0) -> str:
        now = time.time()
        self._codes = {k: v for k, v in self._codes.items() if v[2] > now}
        code = secrets.token_urlsafe(32)
        self._codes[h(code)] = (challenge, name[:40] or "PC", now + CODE_TTL, uid)
        return code

    def redeem(self, code: str, verifier: str) -> str | None:
        """Cambia el código (un solo uso) por el permiso del PC."""
        item = self._codes.pop(h(code), None)
        if not item or item[2] < time.time() or not secrets.compare_digest(item[0], challenge_of(verifier)):
            return None
        tok = secrets.token_urlsafe(32)
        self.d["devices"][h(tok)] = {"id": secrets.token_hex(4), "name": item[1], "created": time.time(),
                                     "seen": time.time(), "by": item[3]}
        self.save()
        return tok

    def device(self, tok: str) -> dict | None:
        dev = self.d["devices"].get(h(tok)) if tok else None
        if dev:
            dev["seen"] = time.time()  # solo en memoria: se guarda con el siguiente cambio
        return dev

    def drop_device(self, dev_id: str) -> bool:
        keep = {k: v for k, v in self.d["devices"].items() if v["id"] != dev_id}
        changed = len(keep) != len(self.d["devices"])
        self.d["devices"] = keep
        self.save()
        return changed

    def pc_alive(self) -> bool:
        return any(time.time() - d["seen"] < DEVICE_ALIVE for d in self.d["devices"].values())

    # ---------------- enlaces para conectar cuentas ----------------
    def new_invite(self) -> str:
        now = time.time()
        self._invites = {k: t for k, t in self._invites.items() if t > now}
        tok = secrets.token_urlsafe(24)
        self._invites[h(tok)] = now + INVITE_TTL
        return tok

    def invite_ok(self, tok: str) -> bool:
        return self._invites.get(h(tok), 0) > time.time()

    def use_invite(self, tok: str) -> bool:
        return self._invites.pop(h(tok), 0) > time.time()

    # ---------------- dónde comentan las cuentas ----------------
    def set_place(self, place: str, running: list[int] | None = None) -> None:
        self.d["place"], self.taking = place, False
        if running is not None:
            self.d["running"] = sorted(set(running))
        self.save()

    def mark(self, uid: int, on: bool) -> None:
        """Recuerda qué cuentas estaban activas: al reiniciar el servidor siguen solas."""
        cur = set(self.d["running"])
        (cur.add if on else cur.discard)(uid)
        self.d["running"] = sorted(cur)
        self.save()

    def public(self, public_url: str) -> dict:
        return {"mode": "server", "url": public_url, "owner": self.owner, "place": self.d["place"],
                "taking": self.taking,
                "devices": [{k: v[k] for k in ("id", "name", "created", "seen")} for v in self.d["devices"].values()]}


_STYLE = ("body{margin:0;min-height:100vh;display:grid;place-items:center;background:#08070d;color:#f1eefb;"
          "font:16px/1.5 system-ui,sans-serif;padding:20px;box-sizing:border-box}"
          "main{max-width:400px;width:100%;background:#110f1a;border:1px solid #2e2942;border-radius:24px;padding:28px;"
          "box-sizing:border-box}h1{font-size:22px;margin:0 0 8px;letter-spacing:-.02em}p{color:#a7a1bd;margin:0 0 20px}"
          "a.b,button{display:block;width:100%;box-sizing:border-box;text-align:center;padding:14px;border:0;"
          "border-radius:14px;background:#6236ff;color:#fff;font:600 16px system-ui,sans-serif;text-decoration:none;"
          "cursor:pointer}a.b.kick{background:#53fc18;color:#000}.err{color:#f2555a}")


def page(title: str, text: str, action: str = "", extra: str = "") -> str:
    """Página suelta (entrada, vincular, invitación). `action` y `extra` son HTML ya escapado."""
    return (f"<!doctype html><html lang=es><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{escape(title)} · Messages AI</title><style>{_STYLE}</style>"
            f"<main><h1>{escape(title)}</h1><p>{escape(text)}</p>{action}{extra}</main></html>")


def link_page(port: int, challenge: str, state: str, name: str) -> str:
    data = json.dumps({"port": port, "challenge": challenge, "state": state, "name": name}).replace("<", "\\u003c")
    return page(
        f"¿Vincular «{name}»?",
        "La app de ese PC podrá leer y cambiar todas tus cuentas, API keys y ajustes. "
        "Acepta solo si acabas de pulsar «Vincular» en tu PC.",
        "<button id=ok>Vincular este PC</button><p class=err id=err></p>",
        f"<script>const d={data};document.getElementById('ok').onclick=async()=>{{"
        "const r=await fetch('/api/link/approve',{method:'POST',headers:{'Content-Type':'application/json','X-KC':'1'},"
        "body:JSON.stringify({challenge:d.challenge,name:d.name})});"
        "if(!r.ok){document.getElementById('err').textContent='No se pudo vincular. Recarga la página.';return}"
        "const j=await r.json();"
        "location.href='http://localhost:'+d.port+'/sync/callback?code='+encodeURIComponent(j.code)+'&state='+encodeURIComponent(d.state)}"
        "</script>")
