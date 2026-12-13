"""Obtención de la URL HLS del directo y captura de audio + frame con ffmpeg.

Estrategia anti-Cloudflare: solo la *resolución* de la URL toca kick.com (streamlink, y
yt-dlp como respaldo). El vídeo en sí se sirve desde la CDN de AWS IVS (playback.live-video.net),
que no pasa por Cloudflare. Cacheamos la URL y solo la re-resolvemos si ffmpeg falla.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings

log = logging.getLogger(__name__)

URL_TTL_S = 15 * 60  # las URLs firmadas de IVS caducan; re-resolvemos periódicamente


class CaptureError(RuntimeError):
    pass


@dataclass
class Capture:
    audio_path: Path | None
    frame_jpeg: bytes | None
    seconds: int
    workdir: Path | None

    @property
    def frame_b64(self) -> str | None:
        return base64.standard_b64encode(self.frame_jpeg).decode() if self.frame_jpeg else None

    def cleanup(self) -> None:
        # Seguridad: solo se borran carpetas temporales propias (data/tmp/<slug>_xxxx).
        if self.workdir is not None and self.workdir.parent.name == "tmp" and self.workdir.is_dir():
            shutil.rmtree(self.workdir, ignore_errors=True)


async def _run(cmd: list[str], timeout: float) -> tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except FileNotFoundError as exc:
        raise CaptureError(f"No se encontró el ejecutable '{cmd[0]}'. ¿Está instalado y en el PATH?") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise CaptureError(f"'{Path(cmd[0]).name}' tardó más de {timeout:.0f}s") from None
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


class StreamCapturer:
    def __init__(self, s: Settings, slug: str) -> None:
        self._s = s
        self._slug = slug
        self._url: str | None = None
        self._url_at = 0.0

    async def resolve_url(self, force: bool = False) -> str:
        if not force and self._url and time.time() - self._url_at < URL_TTL_S:
            return self._url
        page = f"https://kick.com/{self._slug}"
        errors: list[str] = []
        # 1) y 2): librerías dentro del propio proceso (funciona también en el .exe, sin Python aparte)
        for name, fn in (("streamlink", self._streamlink_lib), ("yt-dlp", self._ytdlp_lib)):
            try:
                url = await asyncio.wait_for(asyncio.to_thread(fn, page), timeout=60)
                if url and url.startswith("http"):
                    self._url, self._url_at = url, time.time()
                    return url
                errors.append(f"{name}: sin URL")
            except ImportError:
                errors.append(f"{name}: no instalado")
            except Exception as exc:  # noqa: BLE001 - cada extractor falla a su manera
                errors.append(f"{name}: {str(exc)[:200]}")
        # 3) y 4): ejecutables externos, por si los tienes instalados aparte y más actualizados
        try:
            code, out, err = await _run(
                [self._s.streamlink_path, "--stream-url", page, self._s.stream_quality], timeout=45
            )
            url = out.strip().splitlines()[-1] if out.strip() else ""
            if code == 0 and url.startswith("http"):
                self._url, self._url_at = url, time.time()
                return url
            errors.append(f"streamlink: {(err or out).strip()[:200]}")
        except CaptureError as exc:
            errors.append(str(exc))
        try:  # respaldo
            code, out, err = await _run(
                [self._s.ytdlp_path, "-g", "-f", "worst[height>=360]/worst", "--no-warnings", page],
                timeout=60,
            )
            url = out.strip().splitlines()[0] if out.strip() else ""
            if code == 0 and url.startswith("http"):
                self._url, self._url_at = url, time.time()
                return url
            errors.append(f"yt-dlp: {(err or out).strip()[:200]}")
        except CaptureError as exc:
            errors.append(str(exc))
        raise CaptureError("No se pudo obtener el stream (¿está en directo?): " + " | ".join(errors))

    def _streamlink_lib(self, page: str) -> str | None:
        from streamlink import Streamlink

        streams = Streamlink().streams(page)
        if not streams:
            return None
        for q in [q.strip() for q in self._s.stream_quality.split(",") if q.strip()]:
            if q in streams:
                return streams[q].to_url()
        return streams.get("worst", next(iter(streams.values()))).to_url()

    @staticmethod
    def _ytdlp_lib(page: str) -> str | None:
        import yt_dlp

        opts = {"quiet": True, "no_warnings": True, "noprogress": True, "format": "worst[height>=360]/worst"}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(page, download=False) or {}
        if info.get("url"):
            return info["url"]
        formats = info.get("requested_formats") or info.get("formats") or []
        return formats[0].get("url") if formats else None

    async def capture(self, want_audio: bool = True) -> Capture:
        """Graba los próximos N segundos: audio mono 16 kHz + el último frame."""
        for attempt in (1, 2):
            url = await self.resolve_url(force=attempt == 2)
            workdir = Path(tempfile.mkdtemp(prefix=f"{self._slug}_", dir=self._s.data_dir / "tmp"))
            try:
                return await self._ffmpeg(url, workdir, want_audio)
            except CaptureError as exc:
                shutil.rmtree(workdir, ignore_errors=True)
                if attempt == 2:
                    raise
                log.warning("[%s] Captura falló (%s); re-resolviendo URL", self._slug, exc)
        raise CaptureError("inalcanzable")

    async def _ffmpeg(self, url: str, workdir: Path, want_audio: bool) -> Capture:
        sec = self._s.capture_seconds
        step = max(2, sec // 3)
        cmd = [
            self._s.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y",
            "-rw_timeout", "15000000", "-i", url,
        ]
        if want_audio:
            cmd += ["-map", "0:a:0?", "-t", str(sec), "-ac", "1", "-ar", "16000",
                    str(workdir / "audio.wav")]
        cmd += ["-map", "0:v:0?", "-t", str(sec), "-vf", f"fps=1/{step},scale=768:-2",
                "-q:v", "5", str(workdir / "frame_%02d.jpg")]
        code, _, err = await _run(cmd, timeout=sec + 45)
        frames = sorted(workdir.glob("frame_*.jpg"))
        audio = workdir / "audio.wav"
        has_audio = want_audio and audio.exists() and audio.stat().st_size > 1000
        if code != 0 and not frames and not has_audio:
            raise CaptureError(f"ffmpeg salió con {code}: {err.strip()[:200]}")
        return Capture(
            audio_path=audio if has_audio else None,
            frame_jpeg=frames[-1].read_bytes() if frames else None,
            seconds=sec,
            workdir=workdir,
        )
