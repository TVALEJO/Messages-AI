"""Aviso de nuevas versiones usando la API de Releases de GitHub.

- Endpoint "Get the latest release" (excluye borradores y pre-releases):
  https://docs.github.com/en/rest/releases/releases#get-the-latest-release
- Peticiones condicionales con ETag / If-None-Match: un 304 no consume cuota de la API:
  https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api
- Como máximo una consulta cada 24 h (cache en data/update_check.json).
- Solo avisa: no descarga ni instala nada. Sin internet, no pasa nada.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx

from .version import __version__

log = logging.getLogger(__name__)

CHECK_INTERVAL_S = 24 * 3600
_VER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")


def parse_version(v: str) -> tuple[int, int, int] | None:
    m = _VER_RE.search(v or "")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def is_newer(latest: str, current: str) -> bool:
    lv, cv = parse_version(latest), parse_version(current)
    return bool(lv and cv and lv > cv)


@dataclass
class UpdateInfo:
    current: str = __version__
    latest: str = ""
    url: str = ""
    checked_at: float = 0.0
    etag: str = ""

    @property
    def available(self) -> bool:
        return is_newer(self.latest, self.current)

    def public(self) -> dict:
        return {"current": self.current, "latest": self.latest, "url": self.url, "available": self.available}


class UpdateChecker:
    def __init__(self, repo: str, cache_file: Path, enabled: bool = True, current: str = __version__) -> None:
        self.repo = repo
        self.enabled = enabled
        self._cache = cache_file
        self.info = UpdateInfo(current=current)
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self._cache.read_text(encoding="utf-8"))
            self.info = UpdateInfo(current=self.info.current, latest=data.get("latest", ""),
                                   url=data.get("url", ""), checked_at=float(data.get("checked_at", 0)),
                                   etag=data.get("etag", ""))
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        try:
            d = asdict(self.info)
            d.pop("current", None)
            self._cache.write_text(json.dumps(d), encoding="utf-8")
        except OSError as exc:
            log.debug("No se pudo guardar la cache de actualizaciones: %s", exc)

    async def check(self, http: httpx.AsyncClient, force: bool = False) -> UpdateInfo:
        if not self.enabled:
            return self.info
        if not force and time.time() - self.info.checked_at < CHECK_INTERVAL_S:
            return self.info
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.info.etag:
            headers["If-None-Match"] = self.info.etag
        try:
            resp = await http.get(f"https://api.github.com/repos/{self.repo}/releases/latest",
                                  headers=headers, timeout=10)
        except httpx.HTTPError as exc:
            log.debug("Comprobación de actualizaciones sin conexión: %s", exc)
            return self.info
        if resp.status_code == 304:  # sin cambios desde la última vez
            self.info.checked_at = time.time()
        elif resp.status_code == 200:
            data = resp.json()
            self.info.latest = str(data.get("tag_name", ""))
            self.info.url = str(data.get("html_url", ""))
            self.info.etag = resp.headers.get("ETag", "")
            self.info.checked_at = time.time()
        elif resp.status_code == 404:  # todavía no hay releases publicadas
            self.info.checked_at = time.time()
        else:
            log.debug("GitHub respondió %s al comprobar actualizaciones", resp.status_code)
            return self.info
        self._save()
        if self.info.available:
            log.info("Hay una versión nueva de Messages AI: %s (tienes %s) -> %s",
                     self.info.latest, self.info.current, self.info.url)
        return self.info
