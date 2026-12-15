"""Gestor de sesiones paralelas (una por cuenta) y botón de pánico."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from ..ai import costs
from ..ai.providers import VisionProvider
from ..config import Settings
from ..db import Database
from ..media.transcribe import Transcriber
from ..models import SessionConfig
from .limits import RecentMemory
from .session_runner import SessionRunner, start_of_today

log = logging.getLogger(__name__)


@dataclass
class AppContext:
    settings: Settings
    db: Database
    http: Any            # httpx.AsyncClient
    tokens: Any          # TokenManager
    kick: Any            # KickClient (o un doble en tests)
    transcriber: Transcriber | None
    provider: VisionProvider | None
    panic: bool = False
    # Lo último enviado en cada canal por cualquiera de tus cuentas, para que no repitan lo mismo
    channel_memory: dict[str, RecentMemory] = field(default_factory=dict)


@dataclass
class SessionManager:
    ctx: AppContext
    runners: dict[int, SessionRunner] = field(default_factory=dict)

    def _conflict(self, account_id: int, slug: str) -> str | None:
        if self.ctx.settings.allow_multiple_accounts_same_channel:
            return None
        for r in self.runners.values():
            if r.account_id != account_id and r.running and r.cfg.channel_slug.replace("_", "-") == slug.replace("_", "-"):
                return r.username
        return None

    async def start(self, account_id: int) -> None:
        if self.ctx.panic:
            raise RuntimeError("Pánico activo: desactívalo antes de iniciar sesiones")
        acc = self.ctx.db.get_account(account_id)
        if acc is None:
            raise KeyError("Cuenta no encontrada")
        cfg = self.ctx.db.get_config(account_id)
        if not cfg.channel_slug:
            raise ValueError("Configura el canal (slug) antes de activar")
        other = self._conflict(account_id, cfg.channel_slug)
        if other:
            raise ValueError(f"La cuenta '{other}' ya comenta en '{cfg.channel_slug}'. "
                             "Una sola cuenta por canal para evitar spam. Para permitirlo: "
                             "ALLOW_MULTIPLE_ACCOUNTS_SAME_CHANNEL=true en el archivo .env.")
        old = self.runners.get(account_id)
        if old and old.running:
            await old.stop()
        runner = SessionRunner(self.ctx, account_id, acc.username, cfg)
        self.runners[account_id] = runner
        runner.start()

    async def stop(self, account_id: int) -> None:
        r = self.runners.get(account_id)
        if r:
            await r.stop()

    def pause(self, account_id: int) -> None:
        self._get(account_id).pause()

    def resume(self, account_id: int) -> None:
        self._get(account_id).resume()

    def _get(self, account_id: int) -> SessionRunner:
        r = self.runners.get(account_id)
        if not r or not r.running:
            raise KeyError("La sesión no está activa")
        return r

    async def panic(self) -> None:
        log.warning("¡PÁNICO! Deteniendo todas las sesiones")
        self.ctx.panic = True
        for r in list(self.runners.values()):
            await r.stop()

    def clear_panic(self) -> None:
        self.ctx.panic = False

    async def stop_all(self) -> None:
        for r in list(self.runners.values()):
            await r.stop()

    def apply_config(self, account_id: int, cfg: SessionConfig) -> bool:
        """Guarda config. Devuelve True si la sesión corre y cambió el canal (hay que reiniciarla)."""
        self.ctx.db.save_config(account_id, cfg)
        r = self.runners.get(account_id)
        if r and r.running:
            if r.cfg.channel_slug != cfg.channel_slug:
                return True
            r.cfg = cfg
            limited = r.limiter.wait() > 0
            r.limiter.max_per_hour = min(cfg.max_per_hour, self.ctx.settings.max_messages_per_hour_cap)
            if limited and not r.limiter.wait():
                r.wake()  # se subió el límite: no hace falta esperar más
        return False

    def snapshot(self) -> dict:
        s = self.ctx.settings
        today = start_of_today()
        model = self.ctx.provider.model if self.ctx.provider else ""
        accounts = []
        for acc in self.ctx.db.list_accounts():
            cfg = self.ctx.db.get_config(acc.id)
            r = self.runners.get(acc.id)
            st = r.status if r else None
            accounts.append({
                "account": acc.model_dump(),
                "logged_in": self.ctx.tokens.logged_in(acc.id),
                "config": cfg.model_dump(),
                "running": bool(r and r.running),
                "state": st.state if st else "stopped",
                "detail": st.detail if st else "",
                "last_error": st.last_error if st else "",
                "last_transcript": st.last_transcript if st else "",
                "last_comment": st.last_comment if st else "",
                "is_live": st.is_live if st else None,
                "next_run_in": max(0, int(st.next_run_at - time.time())) if st and st.next_run_at else None,
                "pending": [p.model_dump() for p in st.pending] if st else [],
                "sent_last_hour": self.ctx.db.sent_count_since(acc.id, time.time() - 3600),
                "log_id": self.ctx.db.last_log_id(acc.id),
                "cost_today": round(self.ctx.db.cost_since(today, acc.id), 4),
                "estimate": costs.estimate_hourly(s, model, cfg.min_interval_s, cfg.max_interval_s,
                                                  min(cfg.max_per_hour, s.max_messages_per_hour_cap),
                                                  local=getattr(self.ctx.provider, "local", False)),
            })
        return {
            "panic": self.ctx.panic,
            "model": model,
            "provider": getattr(self.ctx.provider, "label", s.ai_provider) if self.ctx.provider else "sin configurar",
            "transcriber": s.transcriber,
            "cost_today_total": round(self.ctx.db.cost_since(today), 4),
            "global_daily_budget_usd": s.global_daily_budget_usd,
            "min_interval_floor": s.min_interval_floor_seconds,
            "max_per_hour_cap": s.max_messages_per_hour_cap,
            "accounts": accounts,
        }
