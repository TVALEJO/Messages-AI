"""Sincroniza la app del PC con tu versión web (app/web.py), con las mismas reglas que Google.

Las cuentas comentan en un solo sitio a la vez (`place`: "web" o "pc"): así no se duplican los
mensajes ni se pisan los dos al renovar el permiso de Kick, que cambia en cada renovación.
El cajón de claves no se sincroniza: la web tiene el suyo aparte.
"""
from __future__ import annotations

import logging
from typing import Awaitable, Callable
from urllib.parse import urlencode

import httpx

from ..ai.pool import merge_settings
from .google import GoogleError
from .sync import Conflict, GoogleSync

log = logging.getLogger(__name__)


class WebSync(GoogleSync):
    STATE_FILE = "web_link.json"
    NAME = "la web"

    def __init__(self, *args, kick_client_id: str = "", **kw) -> None:
        super().__init__("", "", "", *args, **kw)
        self.kick_client_id = kick_client_id
        self.taking = False
        self.on_remote: Callable[[], Awaitable[None]] | None = None  # tras cada consulta, mira quién comenta
        self._remote: dict = {}

    # ---------------- estado ----------------
    @property
    def available(self) -> bool:
        return True

    @property
    def linked(self) -> bool:
        return bool(self.state.get("token"))

    @property
    def place(self) -> str:
        return self.state.get("place", "pc") if self.linked else "pc"

    def public(self) -> dict:
        return {"mode": "pc", "linked": self.linked, "url": self.state.get("url", ""), "place": self.place,
                "last_sync": self.state.get("last_sync", 0), "error": self.last_error}

    # ---------------- vincular ----------------
    @staticmethod
    def link_url(url: str, port: int, challenge: str, state: str, name: str) -> str:
        return f"{url}/vincular?" + urlencode({"port": port, "challenge": challenge, "state": state, "name": name})

    async def link(self, code: str, verifier: str, url: str = "") -> str:
        r = await self.http.post(f"{url}/api/sync/token", json={"code": code, "verifier": verifier,
                                 "kick_client_id": self.kick_client_id},
                                 headers={"X-KC": "1"}, timeout=20)
        if r.status_code != 200:
            raise GoogleError(_detail(r))
        self.state = {"token": r.json()["token"], "url": url, "place": "pc"}
        self._save()
        try:
            await self.sync(first=True)
        except Exception:
            await self.unlink()
            raise
        return url

    async def unlink(self) -> None:
        if self.linked:
            try:
                await self._call("DELETE", "/api/sync/device")
            except (GoogleError, httpx.HTTPError) as exc:
                log.warning("No se pudo avisar a la web: %s", exc)
        self.state, self.last_error, self.taking = {}, "", False
        self.path.unlink(missing_ok=True)

    # ---------------- transporte ----------------
    async def _call(self, method: str, path: str, body: dict | None = None, timeout: float = 30) -> dict:
        r = await self.http.request(method, self.state["url"] + path, json=body, timeout=timeout,
                                    headers={"Authorization": f"Bearer {self.state['token']}", "X-KC": "1"})
        if r.status_code == 409:
            raise Conflict(_detail(r))
        if r.status_code == 401:
            raise GoogleError("La web ya no reconoce este PC: desvincúlalo y vuelve a vincularlo")
        if r.status_code != 200:
            raise GoogleError(_detail(r))
        return r.json()

    async def _access(self) -> str:
        return self.state["token"]

    async def _find(self, token: str) -> dict:
        r = self._remote = await self._call("GET", "/api/sync")
        self.taking = bool(r.get("taking"))
        self.state["place"] = r["place"]
        return {"id": "web", "modifiedTime": r["rev"]}

    async def _download(self, token: str, meta: dict) -> dict:
        snap = self._remote["snapshot"]
        if not self._remote.get("fresh"):
            return snap
        # Web recién creada: manda lo que ya tienes en este PC; de la web solo se suman cuentas nuevas
        mine = {a["kick_user_id"]: a for a in self.snapshot()["accounts"]}
        accounts = [{**a, **{k: mine[a["kick_user_id"]][k] for k in ("label", "config")}}
                    if a["kick_user_id"] in mine else a for a in snap["accounts"]]
        return {**snap, "accounts": accounts, "settings": merge_settings(self.snapshot()["settings"], snap["settings"])}

    async def _upload(self, token: str, snap: dict, meta: dict | None) -> dict:
        r = await self._call("PUT", "/api/sync", {"base": meta["modifiedTime"] if meta else "", "snapshot": snap})
        return {"modifiedTime": r["rev"]}

    # ---------------- dónde comentan ----------------
    async def set_place(self, place: str, running: list[int] | None = None) -> list[int]:
        r = await self._call("POST", "/api/sync/place", {"place": place, "running": running}, timeout=90)
        self.state["place"], self.taking = place, False
        self._save()
        return r["running"]

    async def check_place(self) -> str:
        """Pregunta a la web dónde comentan las cuentas; sin conexión vale lo último que se supo."""
        if self.linked:
            try:
                self.state["place"] = (await self._call("GET", "/api/sync/place", timeout=8))["place"]
            except (GoogleError, httpx.HTTPError) as exc:
                log.warning("No se pudo preguntar a la web quién comenta: %s", exc)
        return self.place

    async def sync(self, first: bool = False) -> None:
        for attempt in range(3):
            try:
                await super().sync(first)
                break
            except Conflict:  # alguien tocó algo en la web justo ahora: se vuelve a mezclar
                if attempt == 2:
                    raise
        if self.linked and not first and self.on_remote:
            await self.on_remote()


def _detail(r: httpx.Response) -> str:
    try:
        return f"La web respondió: {r.json()['detail']}"
    except (ValueError, KeyError, TypeError):
        return f"La web respondió con un error {r.status_code}. Revisa la dirección"

