"""Actualizaciones desde GitHub Releases: comprobar, descargar, verificar y aplicar.

API (documentación oficial revisada en diciembre de 2026):
- Última versión estable: GET /repos/{owner}/{repo}/releases/latest ("the most recent
  non-prerelease, non-draft release").
  https://docs.github.com/en/rest/releases/releases#get-the-latest-release
- Canal beta: GET /repos/{owner}/{repo}/releases?per_page=N (incluye pre-releases).
- Descarga de assets: browser_download_url (repo público) o
  GET /repos/{owner}/{repo}/releases/assets/{id} con Accept: application/octet-stream
  (repo privado; la API responde 200 o 302).  https://docs.github.com/en/rest/releases/assets
- Peticiones condicionales con ETag/If-None-Match; sin token el límite es 60 peticiones/hora.
  https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api

Cómo se instala según cómo se ejecuta Messages AI:
- exe : MessagesAI.exe (+ .sha256). Lo aplica el propio exe nuevo (`--apply-update`).
- zip : código fuente sin git. messages-ai-vX.Y.Z.zip (+ .sha256), lo aplica update_helper.py.
- git : clon de git. `git pull --ff-only` si no hay cambios locales.
En todos los casos: copia de seguridad, relanzar, comprobar que arranca y volver atrás si no.
Los errores internos van al log; al usuario le llegan mensajes claros.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import httpx

from .version import __version__

log = logging.getLogger(__name__)

API = "https://api.github.com"
API_VERSION = "2026-03-10"
EXE_ASSET = "MessagesAI.exe"
ZIP_ASSET_RE = re.compile(r"^messages-ai-v[\w.\-]+\.zip$")
MODES = ("auto", "ask", "off")


# --------------------------------------------------------------------------- semver
_SEMVER = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z.\-]+))?")


def parse_version(v: str) -> tuple[int, int, int] | None:
    """(mayor, menor, parche) o None. Se mantiene por compatibilidad."""
    p = parse_semver(v)
    return p[:3] if p else None


def parse_semver(v: str) -> tuple[int, int, int, tuple] | None:
    m = _SEMVER.search(v or "")
    if not m:
        return None
    pre = tuple(int(x) if x.isdigit() else x for x in m.group(4).split(".")) if m.group(4) else ()
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), pre


def _pre_key(pre: tuple) -> tuple:
    # Semver: sin pre-release > con pre-release; números < textos; comparación campo a campo
    if not pre:
        return (1,)
    return (0, *[(0, x, "") if isinstance(x, int) else (1, 0, x) for x in pre])


def semver_key(v: str) -> tuple | None:
    p = parse_semver(v)
    return (p[0], p[1], p[2], _pre_key(p[3])) if p else None


def is_newer(latest: str, current: str) -> bool:
    lk, ck = semver_key(latest), semver_key(current)
    return bool(lk and ck and lk > ck)


# --------------------------------------------------------------------------- modelo
@dataclass
class Asset:
    name: str
    size: int
    download_url: str    # browser_download_url
    api_url: str         # url (para repos privados con token)


@dataclass
class Release:
    tag: str = ""
    name: str = ""
    notes: str = ""
    url: str = ""
    published_at: str = ""
    prerelease: bool = False
    assets: list[Asset] = field(default_factory=list)

    @classmethod
    def from_api(cls, d: dict) -> "Release":
        return cls(
            tag=str(d.get("tag_name") or ""), name=str(d.get("name") or ""), notes=str(d.get("body") or ""),
            url=str(d.get("html_url") or ""), published_at=str(d.get("published_at") or ""),
            prerelease=bool(d.get("prerelease")),
            assets=[Asset(str(a.get("name")), int(a.get("size") or 0), str(a.get("browser_download_url") or ""),
                          str(a.get("url") or "")) for a in d.get("assets") or [] if a.get("name")],
        )

    def asset(self, name_or_re) -> Asset | None:
        for a in self.assets:
            if (a.name == name_or_re) if isinstance(name_or_re, str) else name_or_re.match(a.name):
                return a
        return None


def install_kind(frozen: bool, base_dir: Path) -> str:
    if frozen:
        return "exe"
    return "git" if (base_dir / ".git").exists() else "zip"


class UpdateError(RuntimeError):
    """Error con un mensaje apto para el usuario."""


def parse_sha256_file(text: str) -> str:
    m = re.search(r"\b([0-9a-fA-F]{64})\b", text or "")
    if not m:
        raise UpdateError("El archivo .sha256 de la versión no es válido")
    return m.group(1).lower()


# --------------------------------------------------------------------------- actualizador
class Updater:
    def __init__(self, repo: str, data_dir: Path, base_dir: Path, *, current: str = __version__,
                 kind: str = "zip", token: str = "", mode: str = "ask", beta: bool = False,
                 interval_hours: float = 6.0, enabled: bool = True) -> None:
        self.repo, self.data_dir, self.base_dir = repo, data_dir, base_dir
        self.current, self.kind, self.token = current, kind, token
        self.mode = mode if mode in MODES else "ask"
        self.beta, self.interval_hours, self.enabled = beta, interval_hours, enabled
        self.cache_file = data_dir / "update_check.json"
        self.dl_dir = data_dir / "updates"
        self.release = Release()
        self.checked_at = 0.0
        self.etags: dict[str, str] = {}
        self.phase = "idle"          # idle | downloading | verifying | ready | applying | error
        self.checking = False
        self.progress = 0.0
        self.error = ""
        self.downloaded: Path | None = None
        self.last_result: dict | None = self._pop_result()
        self._lock = asyncio.Lock()
        self._load()

    # ----------------------------------------------------------- persistencia
    def _load(self) -> None:
        try:
            d = json.loads(self.cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.checked_at = float(d.get("checked_at", 0))
        self.etags = d.get("etags") or {}
        rel = d.get("release") or {}
        rel["assets"] = [Asset(**a) for a in rel.get("assets", [])]
        try:
            self.release = Release(**rel)
        except TypeError:
            self.release = Release()
        f = self.dl_dir / f"ready-{self.release.tag}.json"
        if self.release.tag and f.exists():
            try:
                path = Path(json.loads(f.read_text(encoding="utf-8"))["path"])
                if path.exists():
                    self.downloaded, self.phase = path, "ready"
            except (OSError, ValueError, KeyError):
                pass

    def _save(self) -> None:
        try:
            self.cache_file.write_text(json.dumps(
                {"checked_at": self.checked_at, "etags": self.etags, "release": asdict(self.release)}),
                encoding="utf-8")
        except OSError as exc:
            log.debug("No se pudo guardar la cache de actualizaciones: %s", exc)

    def _pop_result(self) -> dict | None:
        p = self.data_dir / "update_status.json"
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            p.unlink()
            return d
        except (OSError, ValueError):
            return None

    # ----------------------------------------------------------- estado
    @property
    def available(self) -> bool:
        return is_newer(self.release.tag, self.current)

    def configure(self, mode: str | None = None, beta: bool | None = None,
                  interval_hours: float | None = None) -> None:
        if mode in MODES:
            self.mode = mode
        if beta is not None and beta != self.beta:
            self.beta = beta
            self.checked_at = 0  # cambiar de canal obliga a consultar de nuevo
        if interval_hours:
            self.interval_hours = max(1.0, float(interval_hours))

    def public(self) -> dict:
        r = self.release
        return {
            "current": self.current, "latest": r.tag, "available": self.available, "url": r.url,
            "notes": r.notes[:6000], "published_at": r.published_at, "prerelease": r.prerelease,
            "mode": self.mode, "beta": self.beta, "interval_hours": self.interval_hours, "kind": self.kind,
            "phase": self.phase, "checking": self.checking, "progress": round(self.progress, 3), "error": self.error,
            "ready": self.phase == "ready" and self.available, "checked_at": self.checked_at,
            "last_result": self.last_result,
        }

    def _headers(self, accept: str = "application/vnd.github+json") -> dict:
        h = {"Accept": accept, "X-GitHub-Api-Version": API_VERSION}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    # ----------------------------------------------------------- comprobar
    def due(self) -> bool:
        return time.time() - self.checked_at >= self.interval_hours * 3600

    async def check(self, http: httpx.AsyncClient, force: bool = False) -> dict:
        """Consulta GitHub. Sin internet o con error: se ignora en silencio y se reintenta luego."""
        if not self.enabled or (not force and (self.mode == "off" or not self.due())):
            return self.public()
        async with self._lock:
            url = (f"{API}/repos/{self.repo}/releases?per_page=20" if self.beta
                   else f"{API}/repos/{self.repo}/releases/latest")
            headers = self._headers()
            if self.etags.get(url):
                headers["If-None-Match"] = self.etags[url]
            self.checking = True
            try:
                resp = await http.get(url, headers=headers, timeout=15)
            except httpx.HTTPError as exc:
                log.debug("Comprobación de actualizaciones sin conexión: %s", exc)
                return self.public()
            finally:
                self.checking = False
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    rel = self._pick(data) if self.beta else Release.from_api(data)
                except (ValueError, TypeError, AttributeError) as exc:
                    log.warning("Respuesta inesperada de GitHub: %s", exc)
                    return self.public()
                if rel.tag != self.release.tag:
                    self.downloaded = None
                    if self.phase == "ready":
                        self.phase = "idle"
                self.release = rel
                self.etags[url] = resp.headers.get("ETag", "")
            elif resp.status_code not in (304, 404):
                log.debug("GitHub respondió %s al comprobar actualizaciones", resp.status_code)
                return self.public()
            self.checked_at = time.time()
            self._save()
            if self.available:
                log.info("Hay una versión nueva de Messages AI: %s (tienes %s)", self.release.tag, self.current)
            return self.public()

    def _pick(self, items: list) -> Release:
        best: Release | None = None
        for d in items:
            if not isinstance(d, dict) or d.get("draft"):
                continue
            rel = Release.from_api(d)
            if semver_key(rel.tag) and (best is None or semver_key(rel.tag) > semver_key(best.tag)):
                best = rel
        return best or Release()

    # ----------------------------------------------------------- descargar
    def _asset_names(self) -> tuple[Asset, Asset]:
        if self.kind == "exe":
            main = self.release.asset(EXE_ASSET)
        else:
            main = self.release.asset(ZIP_ASSET_RE)
        sha = self.release.asset(main.name + ".sha256") if main else None
        if not main or not sha:
            raise UpdateError("Esta versión no trae el archivo de instalación o su comprobación SHA-256")
        return main, sha

    async def _get(self, http: httpx.AsyncClient, asset: Asset):
        if self.token and asset.api_url:
            url, headers = asset.api_url, self._headers("application/octet-stream")
        else:
            url, headers = asset.download_url, {}
        if not url.startswith("https://"):
            raise UpdateError("La descarga no es por HTTPS: cancelada")
        return http.stream("GET", url, headers=headers, timeout=60, follow_redirects=True)

    async def download(self, http: httpx.AsyncClient) -> dict:
        """Descarga en segundo plano con progreso y verifica el SHA-256 publicado en la release."""
        if self.kind == "git":
            raise UpdateError("Esta copia es un clon de git: se actualiza con git pull, sin descargar nada")
        if not self.available:
            raise UpdateError("No hay ninguna versión nueva que descargar")
        if self.phase in ("downloading", "verifying", "applying"):
            return self.public()
        try:
            main, sha_asset = self._asset_names()
            self.phase, self.progress, self.error = "downloading", 0.0, ""
            self.dl_dir.mkdir(parents=True, exist_ok=True)
            async with await self._get(http, sha_asset) as r:
                if r.status_code != 200:
                    raise UpdateError(f"No se pudo descargar la comprobación SHA-256 ({r.status_code})")
                expected = parse_sha256_file((await r.aread()).decode("utf-8", "replace"))
            target = self.dl_dir / f"{self.release.tag}-{main.name}"
            part = target.with_suffix(target.suffix + ".part")
            h = hashlib.sha256()
            done = 0
            async with await self._get(http, main) as r:
                if r.status_code != 200:
                    raise UpdateError(f"No se pudo descargar la versión nueva ({r.status_code})")
                total = int(r.headers.get("Content-Length") or main.size or 0)
                with part.open("wb") as fh:
                    async for chunk in r.aiter_bytes(1 << 16):
                        fh.write(chunk)
                        h.update(chunk)
                        done += len(chunk)
                        if total:
                            self.progress = min(done / total, 1.0)
            self.phase = "verifying"
            if h.hexdigest() != expected:
                part.unlink(missing_ok=True)
                raise UpdateError("La descarga no coincide con su SHA-256: se ha descartado")
            part.replace(target)
            self.downloaded, self.phase, self.progress = target, "ready", 1.0
            (self.dl_dir / f"ready-{self.release.tag}.json").write_text(
                json.dumps({"path": str(target), "sha256": expected}), encoding="utf-8")
            self._prune_downloads(keep=target)
            self._save()  # tras reiniciar, la actualización sigue lista para aplicar
            log.info("Actualización %s descargada y verificada", self.release.tag)
        except UpdateError as exc:
            self.phase, self.error = "error", str(exc)
            log.warning("Actualización: %s", exc)
        except (httpx.HTTPError, OSError) as exc:
            self.phase, self.error = "error", "No se pudo descargar la actualización. Se reintentará más tarde."
            log.warning("Fallo al descargar la actualización: %s", exc)
        return self.public()

    def _prune_downloads(self, keep: Path) -> None:
        for p in self.dl_dir.iterdir():
            if p != keep and p.name != f"ready-{self.release.tag}.json" and p.is_file() and p.name != "helper.py":
                p.unlink(missing_ok=True)

    # ----------------------------------------------------------- aplicar
    def plan(self, pid: int, relaunch: list[str], python: str = sys.executable) -> dict:
        return {
            "kind": self.kind, "pid": pid, "new": str(self.downloaded or ""), "app_dir": str(self.base_dir),
            "target": sys.executable if self.kind == "exe" else str(self.base_dir),
            "data_dir": str(self.data_dir), "old_version": self.current,
            "new_version": self.release.tag.lstrip("v") if self.kind != "git" else "",
            "relaunch": relaunch, "python": python, "health_timeout": 120, "keep_backups": 2,
        }

    def git_pull(self) -> dict:
        """Clon de git: `git pull --ff-only` con protecciones. Devuelve {old_sha, new_sha, requirements_changed}."""
        git = shutil.which("git")
        if not git:
            raise UpdateError("No encuentro git instalado")

        def run(*args: str) -> str:
            r = subprocess.run([git, *args], cwd=self.base_dir, capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                log.warning("git %s: %s", " ".join(args), r.stderr.strip())
                raise UpdateError(f"git {args[0]} falló. Revisa el log para más detalles.")
            return r.stdout.strip()

        if run("status", "--porcelain"):
            raise UpdateError("Tienes cambios locales sin guardar en git: no actualizo para no pisarlos")
        req = self.base_dir / "requirements.txt"
        before = hashlib.sha256(req.read_bytes()).hexdigest() if req.exists() else ""
        old = run("rev-parse", "HEAD")
        run("pull", "--ff-only")
        new = run("rev-parse", "HEAD")
        after = hashlib.sha256(req.read_bytes()).hexdigest() if req.exists() else ""
        return {"old_sha": old, "new_sha": new, "requirements_changed": before != after}

    def start_helper(self, plan: dict) -> None:
        """Lanza el proceso que aplicará la actualización cuando esta app se cierre."""
        self.dl_dir.mkdir(parents=True, exist_ok=True)
        plan_path = self.dl_dir / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        if self.kind == "exe":
            cmd = [plan["new"], "--apply-update", str(plan_path)]
        else:
            # Copia el ayudante fuera del código que va a sustituir
            helper = self.dl_dir / "helper.py"
            shutil.copyfile(Path(__file__).with_name("update_helper.py"), helper)
            cmd = [plan["python"], str(helper), str(plan_path)]
        kwargs: dict = {"cwd": str(self.data_dir)}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(cmd, **kwargs)  # noqa: S603 - lista de argumentos, sin shell
        self.phase = "applying"
        log.info("Actualización en marcha: Messages AI se cerrará y volverá a abrirse")

    # ----------------------------------------------------------- bucle
    async def loop(self, http: httpx.AsyncClient, busy: Callable[[], bool],
                   apply_now: Callable[[], None], every: float = 60.0) -> None:
        """Comprueba cada `interval_hours`; en modo Automático descarga y aplica cuando no hay sesiones."""
        while True:
            try:
                if self.enabled and self.mode != "off" and self.due():
                    await self.check(http)
                if self.mode == "auto" and self.available and self.kind != "git":
                    if self.phase in ("idle", "error") and not self.downloaded:
                        await self.download(http)
                    if self.phase == "ready" and not busy():
                        apply_now()
                        return
            except Exception as exc:  # noqa: BLE001 - nunca tumbar la app por esto
                log.warning("Error en el bucle de actualizaciones: %s", exc)
            await asyncio.sleep(every)


def write_health(data_dir: Path, version: str = __version__) -> None:
    """La app nueva confirma que arrancó bien (lo espera el ayudante antes de borrar nada)."""
    import os

    try:
        (data_dir / "update_health.json").write_text(
            json.dumps({"version": version, "pid": os.getpid(), "at": time.time()}), encoding="utf-8")
    except OSError:
        pass
