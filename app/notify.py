"""Avisos por Discord: a un canal (con un webhook o con tu bot) o por mensaje privado (con tu bot).

Se usa solo la API oficial para enviar; el bot puede seguir funcionando a la vez en otro sitio.
La configuración va cifrada en data/avisos.json y no se sincroniza entre el PC y la web.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path

import httpx

from .crypto import TokenCipher

log = logging.getLogger(__name__)
API = "https://discord.com/api/v10"
UA = "DiscordBot (https://github.com/TVALEJO/messages-ai, 1)"
WEBHOOK_RE = re.compile(r"^https://(?:\w+\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/(\d+)/([\w-]+)$")
TOKEN_RE = re.compile(r"^[\w-]+\.[\w-]+\.[\w-]+$")
REPEAT_S = 6 * 3600  # el mismo aviso no se repite antes de este tiempo


class NotifyError(ValueError):
    pass


class Notifier:
    def __init__(self, data_dir: Path, cipher: TokenCipher, http: httpx.AsyncClient, where: str) -> None:
        self.path, self.cipher, self.http, self.where = data_dir / "avisos.json", cipher, http, where
        self.error, self.last = "", 0.0
        self._sent: dict[str, float] = {}
        self._dm = ""
        self._tasks: set[asyncio.Task] = set()
        try:
            self.d: dict = cipher.decrypt_json(self.path.read_bytes())
        except (OSError, ValueError):
            self.d = {}

    # ---------------- configuración ----------------
    def public(self) -> dict:
        return {"enabled": bool(self.d.get("secret")), "kind": self.d.get("kind", "channel"),
                "target": self.d.get("target", ""), "error": self.error, "last": self.last}

    @staticmethod
    def check(kind: str, target: str, secret: str) -> dict:
        target, secret = target.strip(), secret.strip()
        if kind == "webhook":
            m = WEBHOOK_RE.match(secret)
            if not m:
                raise NotifyError("Esa no es la URL de un webhook de Discord")
            return {"kind": kind, "target": "", "secret": f"{API}/webhooks/{m[1]}/{m[2]}"}
        secret = secret.removeprefix("Bot ").strip()
        if not TOKEN_RE.match(secret):
            raise NotifyError("Ese no parece el token de un bot de Discord")
        if not re.fullmatch(r"\d{15,22}", target):
            raise NotifyError("El ID debe ser un número largo. En Discord: clic derecho y «Copiar ID»")
        return {"kind": kind, "target": target, "secret": secret}

    def save(self, d: dict) -> None:
        self.d = {**{k: v for k, v in self.d.items() if k == "version"}, **d}
        self._dm, self.error = "", ""
        self.path.write_bytes(self.cipher.encrypt_json(self.d))

    def clear(self) -> None:
        self.d, self._dm, self.error = {}, "", ""
        self.path.unlink(missing_ok=True)

    # ---------------- envío ----------------
    async def _post(self, url: str, body: dict, token: str = "") -> dict:
        headers = {"User-Agent": UA, **({"Authorization": f"Bot {token}"} if token else {})}
        for attempt in (1, 2):
            try:
                r = await self.http.post(url, json=body, headers=headers, timeout=15)
            except httpx.HTTPError as exc:  # sin la URL en el mensaje: la de un webhook es secreta
                raise NotifyError(f"No se pudo conectar con Discord ({type(exc).__name__})") from None
            if r.status_code == 429 and attempt == 1:
                try:
                    wait = float(r.json().get("retry_after", 5))
                except ValueError:
                    wait = 5.0
                if wait <= 60:
                    await asyncio.sleep(wait)
                    continue
            break
        if r.status_code < 300:
            return r.json() if r.content else {}
        try:
            code = int(r.json().get("code", 0))
        except (ValueError, TypeError, AttributeError):
            code = 0
        if r.status_code == 401:
            raise NotifyError("Discord no acepta el token del bot")
        if code == 50007:
            raise NotifyError("El bot no puede escribirte por privado: comparte un servidor con él y permite sus mensajes")
        if r.status_code == 403:
            raise NotifyError("El bot no tiene permiso para escribir en ese canal")
        if r.status_code == 404 or code in (10003, 10013, 10015, 50033):
            raise NotifyError("Discord no encuentra ese destino. Revisa el ID")
        raise NotifyError(f"Discord respondió con un error {r.status_code}")

    async def send(self, text: str, d: dict | None = None) -> None:
        d = d or self.d
        body = {"content": f"**Messages AI** ({self.where})\n{text}"[:1900], "allowed_mentions": {"parse": []}}
        if d["kind"] == "webhook":
            await self._post(d["secret"], body)
        else:
            channel = d["target"]
            if d["kind"] == "dm":
                if d is not self.d or not self._dm:
                    channel = str((await self._post(f"{API}/users/@me/channels", {"recipient_id": d["target"]}, d["secret"]))["id"])
                    if d is self.d:
                        self._dm = channel
                else:
                    channel = self._dm
            await self._post(f"{API}/channels/{channel}/messages", body, d["secret"])
        self.last, self.error = time.time(), ""

    def emit(self, key: str, text: str, repeat: float = REPEAT_S) -> None:
        """Avisa en segundo plano; el mismo aviso no se repite enseguida. Nunca interrumpe a quien avisa."""
        now = time.time()
        if not self.d.get("secret") or now - self._sent.get(key, 0) < repeat:
            return
        self._sent[key] = now

        async def go():
            try:
                await self.send(text)
            except Exception as exc:  # noqa: BLE001
                self._sent.pop(key, None)
                self.error = str(exc) if isinstance(exc, NotifyError) else type(exc).__name__
                log.warning("No se pudo avisar por Discord: %s", self.error)
        t = asyncio.get_running_loop().create_task(go())
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    def new_version(self, version: str, text: str) -> None:
        """Una sola vez por versión, aunque se reinicie."""
        if self.d.get("secret") and self.d.get("version") != version:
            self.d["version"] = version
            self.path.write_bytes(self.cipher.encrypt_json(self.d))
            self.emit("version:" + version, text)
