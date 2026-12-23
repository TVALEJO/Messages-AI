"""Sincroniza cuentas de Kick, configuración y API keys con la cuenta de Google del usuario.

Todo va en un único archivo JSON dentro de la carpeta privada de la app en su Google Drive
(appDataFolder): solo esta app puede leerlo y solo con su cuenta de Google. Así, al abrir
Messages AI en otro PC y entrar con la misma cuenta de Google, se recupera todo.

Reglas de fusión:
- Primer enlace en un PC: se unen las cuentas y las API keys locales y las de la nube; en los demás
  ajustes gana la nube si existen (es "tu cuenta central").
- Después: lo que cambias en este PC desde la última sincronización gana (borrar una cuenta,
  su etiqueta/configuración, los ajustes de IA); lo demás se toma de la nube, incluido lo que se
  borró en otro PC.
- Para la misma cuenta de Kick gana lo último que pasó: iniciar sesión, renovar el token o
  cerrar sesión (campo updated_at del token).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from .. import user_settings
from ..ai.pool import merge_settings
from ..crypto import TokenCipher
from ..db import Database
from ..models import SessionConfig
from . import google

log = logging.getLogger(__name__)
FORMAT = "messages-ai-sync"
# Lo que tenía SessionConfig hasta la v1.8: un PC que aún no apuntó sus campos viene de ahí
OLD_FIELDS = [f for f in SessionConfig.model_fields
              if not f.startswith("schedule_") and f not in ("read_chat", "timezone")]
OnApplied = Callable[[bool, list[int]], Awaitable[None]]


def _fresh(tok: dict) -> tuple[int, float]:
    """Orden de "más reciente": los tokens con updated_at (v1.3+) ganan a los antiguos;
    entre dos antiguos, el que caduca más tarde."""
    if tok.get("updated_at"):
        return 1, float(tok["updated_at"])
    return 0, float(tok.get("expires_at", 0))


class Conflict(google.GoogleError):
    """La otra copia cambió mientras se mezclaba: hay que repetir."""


class GoogleSync:
    STATE_FILE = "google.json"
    NAME = "Google"

    def __init__(self, client_id: str, client_secret: str, redirect_uri: str, data_dir: Path,
                 db: Database, cipher: TokenCipher, encryption_key: str, http: httpx.AsyncClient,
                 on_applied: OnApplied | None = None) -> None:
        self.client_id, self.client_secret, self.redirect_uri = client_id, client_secret, redirect_uri
        self.data_dir, self.db, self.cipher, self.key, self.http = data_dir, db, cipher, encryption_key, http
        self.on_applied = on_applied
        self.apply_config: Callable[[int, SessionConfig], Awaitable[None]] | None = None
        self.path = data_dir / self.STATE_FILE
        self.state: dict = self._load()
        self.last_error = ""
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ estado local (cifrado)
    def _load(self) -> dict:
        try:
            return self.cipher.decrypt_json(self.path.read_bytes())
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        self.path.write_bytes(self.cipher.encrypt_json(self.state))

    @property
    def available(self) -> bool:
        return bool(self.client_id)

    @property
    def linked(self) -> bool:
        return bool(self.state.get("refresh_token"))

    def public(self) -> dict:
        return {"available": self.available, "linked": self.linked, "email": self.state.get("email", ""),
                "name": self.state.get("name", ""), "last_sync": self.state.get("last_sync", 0),
                "error": self.last_error}

    async def _access(self) -> str:
        if self.state.get("expires_at", 0) - time.time() < 120:
            tok = await google.refresh(self.http, self.client_id, self.client_secret, self.state.get("refresh_token", ""))
            self.state.update(tok)
            self._save()
        return self.state["access_token"]

    # ------------------------------------------------------------ login / logout
    async def link(self, code: str, verifier: str) -> str:
        tok = await google.exchange_code(self.http, self.client_id, self.client_secret,
                                         self.redirect_uri, code, verifier)
        info = await google.userinfo(self.http, tok["access_token"])
        prev_sub = self.state.get("sub")
        self.state = {**tok, "email": info.get("email", ""), "name": info.get("name", ""), "sub": info.get("sub", "")}
        if prev_sub and prev_sub != self.state["sub"]:
            log.info("Cambio de cuenta de Google: se fusiona con la nueva")
        self._save()
        await self.sync(first=True)
        return self.state["email"]

    async def unlink(self) -> None:
        tok = self.state.get("refresh_token") or self.state.get("access_token")
        if tok:
            try:
                await google.revoke(self.http, tok)
            except httpx.HTTPError as exc:
                log.warning("No se pudo revocar el acceso de Google: %s", exc)
        self.state, self.last_error = {}, ""
        self.path.unlink(missing_ok=True)

    # ------------------------------------------------------------ instantánea local
    def snapshot(self) -> dict:
        accounts = []
        for acc in self.db.list_accounts():
            blob = self.db.get_token_blob(acc.id)
            try:
                token = self.cipher.decrypt_json(blob) if blob else None
            except ValueError:
                token = None
            if token is None:  # no se puede descifrar: no se sube
                continue
            accounts.append({"kick_user_id": acc.kick_user_id, "username": acc.username, "label": acc.label,
                             "token": token, "config": self.db.get_config(acc.id).model_dump()})
        accounts.sort(key=lambda a: a["kick_user_id"])
        return {"format": FORMAT, "version": 1, "settings": user_settings.load(self.data_dir, self.key),
                "accounts": accounts}

    @staticmethod
    def _h(obj) -> str:
        return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def _acc_hash(self, acc_id: int, label: str) -> str:
        """Huella con los campos que existían en la última sincronización: actualizar la app no es editar."""
        fields = self.state.get("fields", OLD_FIELDS)
        cfg = {k: v for k, v in self.db.get_config(acc_id).model_dump().items() if k in fields}
        return self._h({"label": label, "config": cfg})

    @staticmethod
    def _hash(snap: dict) -> str:
        body = {k: v for k, v in snap.items() if k != "updated_at"}
        return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    # ------------------------------------------------------------ aplicar la nube
    async def _apply(self, remote: dict, first: bool) -> None:
        if remote.get("format") != FORMAT:
            raise google.GoogleError("El archivo de la nube no es de Messages AI")
        settings_changed = False
        rs = remote.get("settings") or {}
        mine_settings = user_settings.load(self.data_dir, self.key)
        if first and rs:
            rs = merge_settings(rs, mine_settings)
        edited_here = not first and self._h(mine_settings) != self.state.get("settings_hash")
        if rs and rs != mine_settings and not edited_here:
            user_settings.replace(self.data_dir, self.key, rs)
            settings_changed = True

        local = {a.kick_user_id: a for a in self.db.list_accounts()}
        synced = set(self.state.get("synced_ids", []))
        acc_hashes = self.state.get("acc_hashes", {})
        remote_ids = set()
        for ra in remote.get("accounts", []):
            uid = int(ra["kick_user_id"])
            remote_ids.add(uid)
            if not first and uid in synced and uid not in local:
                continue  # la borraste en este PC: no la resucites
            tok = ra["token"]
            if uid in local:
                try:
                    mine = self.cipher.decrypt_json(self.db.get_token_blob(local[uid].id) or b"")
                    if _fresh(mine) > _fresh(tok):
                        tok = mine
                except ValueError:
                    pass
            acc_id = self.db.upsert_account(uid, ra.get("username", ""), self.cipher.encrypt_json(tok))
            if uid in local and not first and self._acc_hash(acc_id, local[uid].label) != acc_hashes.get(str(uid)):
                continue  # editaste su etiqueta/configuración en este PC: gana la tuya
            self.db.set_label(acc_id, ra.get("label", ""))
            try:
                # Lo que una versión anterior no conoce se queda como está aquí
                cfg = SessionConfig.model_validate({**self.db.get_config(acc_id).model_dump(), **(ra.get("config") or {})})
            except ValueError:
                continue
            if self.apply_config and uid in local:  # la cuenta puede estar comentando ahora mismo
                if cfg != self.db.get_config(acc_id):
                    await self.apply_config(acc_id, cfg)
            else:
                self.db.save_config(acc_id, cfg)

        removed: list[int] = []
        if not first:
            for uid, acc in local.items():
                if uid not in remote_ids and uid in synced:  # se borró en otro PC
                    self.db.delete_account(acc.id)
                    removed.append(acc.id)
        if self.on_applied and (settings_changed or removed or remote_ids - set(local)):
            await self.on_applied(settings_changed, removed)

    # ------------------------------------------------------------ transporte (WebSync lo cambia)
    async def _find(self, token: str) -> dict | None:
        return await google.find_sync_file(self.http, token)

    async def _download(self, token: str, meta: dict) -> dict:
        return await google.download(self.http, token, meta["id"])

    async def _upload(self, token: str, snap: dict, meta: dict | None) -> dict:
        return await google.upload(self.http, token, {**snap, "updated_at": time.time()}, meta["id"] if meta else None)

    # ------------------------------------------------------------ sincronizar
    async def sync(self, first: bool = False) -> None:
        if not self.linked:
            return
        async with self._lock:
            try:
                token = await self._access()
                meta = await self._find(token)
                fields = list(SessionConfig.model_fields)
                updated = self.state.get("fields", OLD_FIELDS) != fields  # app actualizada: hay ajustes que no bajó
                if meta and (updated or meta.get("modifiedTime") != self.state.get("remote_modified")):
                    await self._apply(await self._download(token, meta), first)
                    self.state["remote_modified"] = meta.get("modifiedTime")
                snap = self.snapshot()
                digest = self._hash(snap)
                if not meta or digest != self.state.get("pushed_hash"):
                    res = await self._upload(token, snap, meta)
                    self.state["remote_modified"] = res.get("modifiedTime")
                    self.state["pushed_hash"] = digest
                self.state["synced_ids"] = [a["kick_user_id"] for a in snap["accounts"]]
                self.state["settings_hash"] = self._h(snap["settings"])
                self.state["acc_hashes"] = {str(a["kick_user_id"]): self._h({"label": a["label"], "config": a["config"]})
                                            for a in snap["accounts"]}
                self.state["fields"] = fields
                self.state["last_sync"] = time.time()
                self.last_error = ""
                self._save()
            except (google.GoogleError, httpx.HTTPError, KeyError, ValueError) as exc:
                self.last_error = str(exc)[:300]
                log.warning("Sincronización con %s falló: %s", self.NAME, exc)
                raise

    async def loop(self, interval: float = 30.0) -> None:
        while True:
            await asyncio.sleep(interval)
            if self.linked:
                try:
                    await self.sync()
                except Exception:  # noqa: BLE001 - ya registrado; se reintenta en el siguiente ciclo
                    pass
