"""Pipeline completo con dobles de prueba (sin red, sin ffmpeg, sin IA real)."""
import asyncio

import pytest

from app.ai.providers import AIResult
from app.db import Database
from app.kick.api import ChannelInfo
from app.media.capture import Capture
from app.media.transcribe import NoTranscriber
from app.models import SessionConfig
from app.pipeline.manager import AppContext, SessionManager
from app.pipeline.session_runner import SessionRunner


class FakeKick:
    def __init__(self, live=True):
        self.sent, self.live = [], live

    async def get_channel(self, account_id, slug):
        return ChannelInfo(123, slug, self.live, "Minecraft", "Survival día 1")

    async def send_chat(self, account_id, bid, content):
        self.sent.append((account_id, bid, content))
        return "id"


class FakeProvider:
    model = "claude-haiku-5-5"

    def __init__(self, texts):
        self.texts, self.calls = list(texts), []

    async def generate(self, system, user_text, frame_b64):
        self.calls.append((system, user_text, frame_b64))
        return AIResult(self.texts.pop(0), 2000, 100, self.model)


class FakeCapturer:
    async def capture(self, want_audio=True):
        return Capture(None, b"\xff\xd8jpeg", 20, None)


def _ctx(settings, provider, kick):
    db = Database(settings.db_path)
    ctx = AppContext(settings=settings, db=db, http=None, tokens=None, kick=kick,
                     transcriber=NoTranscriber(), provider=provider)
    acc = db.upsert_account(1, "mc_account", b"x")
    return ctx, acc


def _runner(ctx, acc, **cfg):
    r = SessionRunner(ctx, acc, "mc_account", SessionConfig(channel_slug="streamer_mc", **cfg))
    r._capturer = FakeCapturer()
    return r


def test_cycle_sends_and_skips_repeats(settings):
    kick = FakeKick()
    prov = FakeProvider(["ese creeper casi te mata jaja", "Ese creeper casi te mata jaja!", "SKIP"])
    ctx, acc = _ctx(settings, prov, kick)
    r = _runner(ctx, acc, require_approval=False, game="Minecraft")

    async def go():
        for _ in range(3):
            await r._cycle()

    asyncio.run(go())
    assert kick.sent == [(acc, 123, "ese creeper casi te mata jaja")]
    system, user, frame = prov.calls[1]
    assert "Minecraft" in system and "ese creeper casi te mata jaja" in user and frame
    assert ctx.db.cost_since(0, acc) > 0
    statuses = [m["status"] for m in ctx.db.recent_messages(acc)]
    assert statuses.count("sent") == 1 and "skipped" in statuses


def test_approval_mode_and_offline(settings):
    kick = FakeKick(live=False)
    prov = FakeProvider(["gg", "qué build más limpia"])
    ctx, acc = _ctx(settings, prov, kick)
    r = _runner(ctx, acc, require_approval=True)

    async def go():
        await r._cycle()                      # offline => no llama a la IA
        assert prov.calls == [] and r.status.is_live is False
        kick.live = True
        await r._cycle()
        assert len(r.status.pending) == 1 and kick.sent == []
        await r._cycle()                      # con pendiente no genera más
        assert len(prov.calls) == 1
        await r.approve(r.status.pending[0].id, "editado por mí")

    asyncio.run(go())
    assert kick.sent[0][2] == "editado por mí"


def test_hourly_limit_blocks_ai_calls(settings):
    kick = FakeKick()
    prov = FakeProvider(["uno", "dos completamente distinto", "tres"])
    ctx, acc = _ctx(settings, prov, kick)
    r = _runner(ctx, acc, require_approval=False, max_per_hour=1)

    async def go():
        await r._cycle()
        await r._cycle()

    asyncio.run(go())
    assert len(kick.sent) == 1 and len(prov.calls) == 1  # no gasta IA si no puede enviar


def test_budget_pauses(settings):
    prov = FakeProvider(["hola"])
    ctx, acc = _ctx(settings, prov, FakeKick())
    ctx.db.log_usage(acc, "vision", 2.0)
    r = _runner(ctx, acc, require_approval=False, daily_budget_usd=1.0)
    asyncio.run(r._cycle())
    assert prov.calls == [] and r.status.state == "paused"


def test_several_accounts_per_channel_and_panic(settings):
    ctx, acc1 = _ctx(settings, FakeProvider([]), FakeKick())
    acc2 = ctx.db.upsert_account(2, "fn_account", b"x")
    for a in (acc1, acc2):
        ctx.db.save_config(a, SessionConfig(channel_slug="same"))
    mgr = SessionManager(ctx)

    async def go():
        await mgr.start(acc1)
        await mgr.start(acc2)
        assert mgr.runners[acc1].running and mgr.runners[acc2].running
        await mgr.panic()
        assert not mgr.runners[acc1].running and not mgr.runners[acc2].running
        with pytest.raises(RuntimeError):
            await mgr.start(acc1)

    asyncio.run(go())


def test_session_adopts_the_real_channel_slug(settings):
    class HyphenKick(FakeKick):
        async def get_channel(self, account_id, slug):
            return ChannelInfo(123, "las-valijas", True, "", "")

    ctx, acc = _ctx(settings, FakeProvider([]), HyphenKick())
    r = SessionRunner(ctx, acc, "mc_account", SessionConfig(channel_slug="las_valijas", max_chars=99))
    asyncio.run(r._load_channel())
    assert r._capturer._slug == "las-valijas"  # el vídeo también se busca en la URL correcta
    saved = ctx.db.get_config(acc)
    assert saved.channel_slug == "las-valijas" and saved.max_chars == 99
