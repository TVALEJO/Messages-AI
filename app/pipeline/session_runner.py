"""Bucle de una sesión: captura -> transcripción -> IA -> filtros -> (aprobación) -> chat de Kick.

Cada cuenta tiene su propio runner con su propio estado, memoria y límites. Las cuentas del mismo
canal comparten la captura y su transcripción; lo demás no se mezcla.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from ..ai import costs
from ..ai.prompt import clean_output, parse_reply, system_prompt, user_text
from ..kick.api import ChannelInfo, KickAPIError
from ..kick.oauth import KickAuthError
from ..media.capture import CaptureError, SharedCapturer, StreamCapturer
from ..models import PendingMessage, SessionConfig, SessionState
from .filters import clean_transcript, reject_reason
from .limits import HourlyLimiter, RecentMemory, in_schedule, next_delay

if TYPE_CHECKING:
    from .manager import AppContext

log = logging.getLogger(__name__)

PENDING_TTL_S = 180   # un comentario sin aprobar en 3 min ya no es "en tiempo real"
MAX_BACKOFF_S = 600
MAX_LATENCY_S = 60      # un comentario que llega más tarde ya no encaja con lo que se ve
CYCLE_TIMEOUT_S = 300   # si un ciclo se atasca, se corta y se sigue con el siguiente


def start_of_today() -> float:
    now = datetime.now()
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


@dataclass
class RunnerStatus:
    state: SessionState = "stopped"
    detail: str = ""
    last_error: str = ""
    last_transcript: str = ""
    last_comment: str = ""
    next_run_at: float = 0.0
    is_live: bool | None = None
    pending: list[PendingMessage] = field(default_factory=list)


class SessionRunner:
    def __init__(self, ctx: "AppContext", account_id: int, username: str, cfg: SessionConfig) -> None:
        self.ctx = ctx
        self.account_id = account_id
        self.username = username
        self.cfg = cfg
        self.status = RunnerStatus()
        self._task: asyncio.Task | None = None
        self._resume = asyncio.Event()
        self._resume.set()
        self._wake = asyncio.Event()
        self._channel: ChannelInfo | None = None
        self._capturer = self._capturer_for(cfg.channel_slug)
        cap = min(cfg.max_per_hour, ctx.settings.max_messages_per_hour_cap)
        now = time.time()
        history = [m["created_at"] for m in ctx.db.recent_messages(account_id, 200, "sent")
                   if now - m["created_at"] < 3600]
        self.limiter = HourlyLimiter(cap, history)
        self.memory = RecentMemory()
        for m in reversed(ctx.db.recent_messages(account_id, 20, "sent")):
            if m["channel_slug"] == cfg.channel_slug:
                self.memory.add(m["text"])
        self.story: deque[tuple[float, str]] = deque(maxlen=6)  # resúmenes de lo que va pasando
        self._last_note = ""
        self._errors = 0

    def _note(self, status: str, reason: str, text: str = "") -> None:
        """Deja constancia del ciclo en el historial (sin repetir el mismo aviso una y otra vez)."""
        key = f"{status}|{reason}|{text}"
        if key == self._last_note:
            return
        self._last_note = key
        self.ctx.db.log_message(self.account_id, self.cfg.channel_slug, text, status, reason)

    @property
    def _shared(self) -> RecentMemory:
        return self.ctx.channel_memory.setdefault(self.cfg.channel_slug, RecentMemory())

    def _skip(self, reason: str, text: str = "") -> None:
        self.status.detail = reason
        self._note("skipped", reason, text)
        log.info("[%s -> %s] sin comentario: %s", self.username, self.cfg.channel_slug, reason)

    # ------------------------------------------------------------------ control
    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.running:
            return
        self.status.state = "starting"
        self.status.last_error = ""
        self._task = asyncio.create_task(self._loop(), name=f"session-{self.account_id}")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None
        self.status.state = "stopped"
        self.status.detail = "Detenida"
        for p in self.status.pending:
            self.ctx.db.log_message(self.account_id, self.cfg.channel_slug, p.text, "rejected", "sesión detenida")
        self.status.pending.clear()

    def pause(self) -> None:
        self._resume.clear()
        self.status.state = "paused"
        self.status.detail = "En pausa"

    def wake(self) -> None:
        self._wake.set()

    def resume(self) -> None:
        self._resume.set()
        self._wake.set()
        if self.running:
            self.status.state = "running"

    # ------------------------------------------------------------------ loop
    async def _sleep(self, seconds: float) -> None:
        self.status.next_run_at = time.time() + seconds
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def _loop(self) -> None:
        s = self.ctx.settings
        log.info("[%s -> %s] sesión iniciada", self.username, self.cfg.channel_slug)
        self.status.state = "running"
        await self._prepare_audio()
        first = True
        while True:
            await self._resume.wait()
            if self.ctx.panic:
                self.status.detail = "Pánico activo"
                return
            # Primer ciclo rápido para ver resultados pronto; después intervalos aleatorios.
            delay = 8.0 if first else next_delay(
                self.cfg.min_interval_s, self.cfg.max_interval_s, s.min_interval_floor_seconds
            )
            first = False
            self.status.detail = f"Esperando {int(delay)} s"
            full = self.limiter.wait()
            if full:  # se dice en el panel: si no, parece que la cuenta se quedó parada
                delay = max(delay, full + 1)
                self._skip(f"Límite de {self.limiter.max_per_hour} mensajes por hora alcanzado; "
                           f"sigue a las {time.strftime('%H:%M', time.localtime(time.time() + delay))}")
            await self._sleep(delay)
            if not self._resume.is_set() or self.ctx.panic:
                continue
            try:
                try:
                    await asyncio.wait_for(self._cycle(), CYCLE_TIMEOUT_S)
                except asyncio.TimeoutError:
                    raise RuntimeError("El ciclo se quedó atascado y se reinició") from None
                self._errors = 0
                self.status.last_error = ""
            except asyncio.CancelledError:
                raise
            except KickAPIError as exc:
                await self._handle_kick_error(exc)
            except KickAuthError as exc:
                self._fail(f"Auth: {exc}")
                self.ctx.notify(f"auth:{self.account_id}", f"La cuenta «{self.username}» se ha desconectado de Kick y ya no "
                                "comenta. Entra en el panel y pulsa «Volver a entrar».", 60)
                return
            except Exception as exc:  # noqa: BLE001 - registramos y seguimos con backoff
                self._errors += 1
                stage = self.status.detail
                if self._errors == 3 and stage.startswith("Generando"):
                    self.ctx.notify("ia", "La IA lleva varios fallos seguidos: puede ser el saldo o el límite de tus "
                                    "keys. Revísalas en «APIs de IA». Se sigue intentando.")
                elif self._errors == 3 and stage.startswith("Capturando"):
                    self.ctx.notify(f"captura:{self.cfg.channel_slug}", f"No se puede abrir el directo de "
                                    f"«{self.cfg.channel_slug}» desde hace varios intentos. Se sigue intentando.")
                backoff = min(30 * 2 ** (self._errors - 1), MAX_BACKOFF_S)
                self.status.last_error = f"{type(exc).__name__}: {exc}"[:300]
                self._note("error", self.status.last_error)
                log.warning("[%s] error en ciclo (%s); reintento en %ss", self.username, exc, backoff,
                            exc_info=not isinstance(exc, CaptureError))
                self.status.detail = f"Error, reintento en {backoff} s"
                await self._sleep(backoff)

    def _fail(self, msg: str) -> None:
        log.error("[%s] %s", self.username, msg)
        self.status.state = "error"
        self.status.last_error = msg
        self.status.detail = "Detenida por error"
        self._note("error", msg)

    async def _prepare_audio(self) -> None:
        """Carga Whisper antes del primer ciclo: si no, el primer comentario llegaría tarde."""
        prepare = getattr(self.ctx.transcriber, "prepare", None)
        if prepare is None:
            return
        self.status.detail = "Preparando el audio (la primera vez descarga el modelo)"
        try:
            await prepare()
        except Exception as exc:  # noqa: BLE001 - se volverá a intentar al transcribir
            log.warning("[%s] no se pudo preparar la transcripción: %s", self.username, exc)

    async def _handle_kick_error(self, exc: KickAPIError) -> None:
        self.status.last_error = str(exc)
        if not getattr(exc, "logged", False):
            self._note("error", str(exc))
        if exc.status == 429:
            wait = exc.retry_after or 180
            log.warning("[%s] Kick 429: esperando %ss", self.username, wait)
            self.status.detail = f"Rate limit de Kick; espera {int(wait)} s"
            await self._sleep(wait)
        elif exc.status in (401, 403):
            # 403 suele ser: baneado/timeout, modo solo-seguidores/subs, o falta scope.
            self.pause()
            self.status.detail = "Pausada: Kick rechazó la petición (¿ban, timeout o modo restringido?)"
            self.ctx.notify(f"kick:{self.account_id}", f"Kick rechazó a «{self.username}» en «{self.cfg.channel_slug}» "
                            "(¿ban, timeout o chat restringido?). La cuenta queda en pausa.", 60)
        else:
            self._errors += 1
            await self._sleep(min(60 * self._errors, MAX_BACKOFF_S))

    # ------------------------------------------------------------------ ciclo
    def _budget_ok(self) -> tuple[bool, str]:
        today = start_of_today()
        spent = self.ctx.db.cost_since(today, self.account_id)
        if self.cfg.daily_budget_usd and spent >= self.cfg.daily_budget_usd:
            return False, f"Presupuesto diario de la sesión agotado (${spent:.3f})"
        total = self.ctx.db.cost_since(today)
        if self.ctx.settings.global_daily_budget_usd and total >= self.ctx.settings.global_daily_budget_usd:
            return False, f"Presupuesto global diario agotado (${total:.3f})"
        return True, ""

    async def _cycle(self) -> None:
        s = self.ctx.settings
        self._expire_pending()
        if self.cfg.require_approval and self.status.pending:
            self.status.detail = "Esperando tu aprobación"
            return
        if not in_schedule(self.cfg):
            self._skip(f"Fuera de horario: comenta de {self.cfg.schedule_start} a {self.cfg.schedule_end}")
            return
        if not self.limiter.allowed():
            self._skip(f"Límite por hora alcanzado ({self.limiter.max_per_hour}/h)")
            return
        ok, why = self._budget_ok()
        if not ok:
            self.pause()
            self._skip(why)
            self.ctx.notify(f"presupuesto:{self.account_id}", f"«{self.username}» queda en pausa. {why}. "
                            "Para seguir, pulsa «Reanudar» mañana o sube el presupuesto.", 60)
            return

        self.status.detail = "Consultando canal"
        self._channel = await self._load_channel()
        self.status.is_live = self._channel.is_live
        if not self._channel.is_live and self.cfg.skip_if_not_live:
            self._skip("El canal no está en directo")
            return

        feed = self.ctx.chat if self.cfg.read_chat else None
        if feed:
            await feed.ensure(self._channel.broadcaster_user_id)

        self.status.detail = "Capturando stream"
        cap = await self._capturer.capture(want_audio=s.transcriber != "none")
        captured_at = cap.at
        try:
            transcript = ""
            if cap.audio_path:
                self.status.detail = "Transcribiendo"
                transcript, tcost = await cap.transcribe(self.ctx.transcriber)
                transcript = clean_transcript(transcript)
                if tcost:
                    self.ctx.db.log_usage(self.account_id, "transcribe", tcost)
            self.status.last_transcript = transcript[-400:]
            if not transcript and not cap.frame_jpeg:
                self._skip("No se capturó ni imagen ni voz")
                return

            chat = feed.recent(self._channel.broadcaster_user_id,
                               {a.kick_user_id for a in self.ctx.db.list_accounts()}) if feed else []
            self.status.detail = "Generando comentario"
            result = await self.ctx.provider.generate(
                system_prompt(self.cfg),
                user_text(transcript, list(dict.fromkeys(self.memory.items() + self._shared.items())), self._channel.stream_title, self._channel.category,
                          [f"hace {int((time.time() - t) // 60)} min: {x}" for t, x in self.story], chat),
                cap.frame_b64,
            )
            cost = result.cost if result.cost is not None else costs.cost_of(
                s, result.model, result.input_tokens, result.output_tokens,
                local=getattr(self.ctx.provider, "local", False))
            self.ctx.db.log_usage(self.account_id, "vision", cost, result.input_tokens, result.output_tokens)
            if result.refused:
                self._skip("El modelo declinó responder")
                return
            reply = parse_reply(result.text)
            if reply.summary:
                self.story.append((time.time(), reply.summary))
            if not reply.comment:
                self._skip(reply.reason, reply.summary)
                return
            text = clean_output(reply.comment, self.cfg.max_chars)
            if text is None:
                self._skip("El comentario llevaba un enlace", reply.comment[:200])
                return
            bad = reject_reason(text, self.cfg.language)
            if bad:
                self._skip(bad, text)
                return
            if self.memory.is_repetitive(text):
                self._skip("Parecido a un mensaje anterior", text)
                return
            if self._shared.is_repetitive(text):
                self._skip("Otra de tus cuentas ya dijo algo parecido", text)
                return

            if self.cfg.require_approval:
                self.status.pending.append(PendingMessage(
                    id=uuid.uuid4().hex[:10], text=text, created_at=time.time(),
                    frame_b64=cap.frame_b64, transcript=transcript[-300:],
                ))
                self.status.detail = "Comentario listo; esperando aprobación"
                self._note("pending", "esperando tu aprobación", text)
            elif time.time() - captured_at > MAX_LATENCY_S:
                self._skip(f"Llegó tarde ({int(time.time() - captured_at)} s)", text)
            else:
                await self._send(text)
        finally:
            cap.cleanup()

    def _capturer_for(self, slug: str) -> SharedCapturer:
        return self.ctx.captures.channel(slug, lambda: StreamCapturer(self.ctx.settings, slug))

    async def _load_channel(self) -> ChannelInfo:
        """Consulta el canal y, si Kick lo conoce con otro slug, lo corrige en la configuración."""
        ch = await self.ctx.kick.get_channel(self.account_id, self.cfg.channel_slug)
        slug = ch.slug.lower()
        if slug != self.cfg.channel_slug:
            log.info("[%s] canal corregido: %s -> %s", self.username, self.cfg.channel_slug, slug)
            self.cfg = self.cfg.model_copy(update={"channel_slug": slug})
            self.ctx.db.save_config(self.account_id, self.cfg)
            self._capturer = self._capturer_for(slug)
        return ch

    async def _send(self, text: str) -> None:
        if self.ctx.panic:
            raise RuntimeError("Pánico activo: no se envía nada")
        if not self.limiter.allowed():
            raise RuntimeError("Límite por hora alcanzado")
        if self._channel is None:
            self._channel = await self._load_channel()
        try:
            await self.ctx.kick.send_chat(self.account_id, self._channel.broadcaster_user_id, text)
        except KickAPIError as exc:
            self.ctx.db.log_message(self.account_id, self.cfg.channel_slug, text, "failed", str(exc))
            exc.logged = True
            raise
        self.limiter.record()
        self.memory.add(text)
        self._shared.add(text)
        self.status.last_comment = text
        self.ctx.db.log_message(self.account_id, self.cfg.channel_slug, text, "sent")
        self._last_note = ""
        log.info("[%s -> %s] enviado: %s", self.username, self.cfg.channel_slug, text)
        self.status.detail = "Mensaje enviado"

    # ------------------------------------------------------------------ aprobación
    def _expire_pending(self) -> None:
        now = time.time()
        for p in [p for p in self.status.pending if now - p.created_at > PENDING_TTL_S]:
            self.status.pending.remove(p)
            self.ctx.db.log_message(self.account_id, self.cfg.channel_slug, p.text, "rejected", "caducado")

    async def approve(self, pending_id: str, edited_text: str | None = None) -> None:
        p = next((p for p in self.status.pending if p.id == pending_id), None)
        if p is None:
            raise KeyError("Mensaje pendiente no encontrado (¿caducó?)")
        text = clean_output(edited_text, self.cfg.max_chars) if edited_text else p.text
        if not text:
            raise ValueError("Texto vacío o no válido")
        self.status.pending.remove(p)
        await self._send(text)
        self._wake.set()

    def reject(self, pending_id: str) -> None:
        p = next((p for p in self.status.pending if p.id == pending_id), None)
        if p:
            self.status.pending.remove(p)
            self.ctx.db.log_message(self.account_id, self.cfg.channel_slug, p.text, "rejected", "manual")
            self._wake.set()
