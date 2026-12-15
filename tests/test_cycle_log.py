"""Registro de cada ciclo, filtros, transcripción automática y varias cuentas a la vez."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app import lifecycle
from app.ai import costs
from app.ai.prompt import parse_reply
from app.ai.providers import AIResult
from app.media import transcribe as tr
from app.models import SessionConfig
from app.pipeline import session_runner as sr
from app.pipeline.filters import clean_transcript, reject_reason
from app.pipeline.manager import SessionManager

from .test_pipeline import FakeCapturer, FakeKick, FakeProvider, _ctx, _runner


def _json(comment, safe=True, summary="está construyendo"):
    return json.dumps({"resumen": summary, "comentario": comment, "seguro": safe}, ensure_ascii=False)


def test_parse_reply_variants():
    r = parse_reply("```json\n" + _json("qué buen tiro") + "\n```")
    assert (r.comment, r.summary, r.reason) == ("qué buen tiro", "está construyendo", "")
    assert parse_reply(_json("algo", safe=False)).comment == ""
    assert parse_reply(_json("algo", safe="false")).reason == "Nada claro que comentar"
    assert parse_reply("qué buen tiro").comment == "qué buen tiro"      # modelo que ignora el formato
    assert parse_reply("SKIP").reason == "Nada claro que comentar"
    assert parse_reply("skipeaste la intro jaja").comment                # no es la palabra SKIP
    assert "vacía" in parse_reply("  ").reason
    assert "incompleta" in parse_reply('{"resumen": "se cor').reason


def test_filters():
    assert reject_reason("ese creeper casi te mata jaja") is None
    assert reject_reason("no entiendo nada de lo que dice")
    assert reject_reason("vaya tiro con la") == "Frase incompleta"
    assert reject_reason("go for la", "inglés") is None
    assert clean_transcript("Vamos equipo. Subtítulos realizados por la comunidad de Amara.org") == "Vamos equipo."
    assert clean_transcript("¡Gracias por ver el video!") == ""


def test_every_cycle_leaves_a_trace(settings):
    prov = FakeProvider([_json("", safe=False), _json("", safe=False), "", _json("la casa te quedó brutal"),
                         _json("la casa te quedó brutal")])
    ctx, acc = _ctx(settings, prov, FakeKick())
    r = _runner(ctx, acc, require_approval=False)

    async def go():
        for _ in range(5):
            await r._cycle()

    asyncio.run(go())
    rows = [(m["status"], m["detail"]) for m in reversed(ctx.db.recent_messages(acc))]
    assert rows == [("skipped", "Nada claro que comentar"),             # el segundo aviso igual no se repite
                    ("skipped", "La IA devolvió una respuesta vacía"),
                    ("sent", ""),
                    ("skipped", "Parecido a un mensaje anterior")]
    assert "está construyendo" in prov.calls[-1][1]                      # recuerda lo que pasó antes


def test_pending_survives_in_history(settings):
    ctx, acc = _ctx(settings, FakeProvider([_json("qué buena jugada")]), FakeKick())
    r = _runner(ctx, acc, require_approval=True)

    async def go():
        await r._cycle()
        await r.stop()

    asyncio.run(go())
    assert [(m["status"], m["text"]) for m in ctx.db.recent_messages(acc)] == [
        ("rejected", "qué buena jugada"), ("pending", "qué buena jugada")]


def test_late_comment_is_dropped_and_real_cost_used(settings, monkeypatch):
    monkeypatch.setattr(sr, "MAX_LATENCY_S", -1)

    class P(FakeProvider):
        async def generate(self, *a):
            return AIResult(_json("buen tiro"), 1000, 100, "x/desconocido", cost=0.0001)

    kick = FakeKick()
    ctx, acc = _ctx(settings, P([]), kick)
    asyncio.run(_runner(ctx, acc, require_approval=False)._cycle())
    assert kick.sent == [] and "Llegó tarde" in ctx.db.recent_messages(acc)[0]["detail"]
    assert ctx.db.cost_since(0, acc) == pytest.approx(0.0001)


def test_cycle_error_is_logged_and_stuck_cycle_is_cut(settings, monkeypatch):
    monkeypatch.setattr(sr, "CYCLE_TIMEOUT_S", 0.05)
    monkeypatch.setattr(sr, "next_delay", lambda *a: 0)
    ctx, acc = _ctx(settings, FakeProvider([]), FakeKick())
    r = _runner(ctx, acc)

    async def stuck():
        await asyncio.sleep(30)

    async def go():
        r._cycle = stuck
        r._sleep = lambda s: asyncio.sleep(0 if s == 8.0 else 5)
        r.start()
        await asyncio.sleep(0.4)
        await r.stop()

    asyncio.run(go())
    assert "atascado" in ctx.db.recent_messages(acc)[0]["detail"]


def test_several_accounts_run_in_parallel_without_mixing(settings, monkeypatch):
    """Cuatro cuentas en cuatro canales a la vez: cada una con su canal, sus mensajes y su historial."""
    monkeypatch.setattr(sr, "StreamCapturer", lambda s, slug: FakeCapturer())
    busy = {"now": 0, "max": 0}

    class P(FakeProvider):
        async def generate(self, system, user_text, frame):
            busy["now"] += 1
            busy["max"] = max(busy["max"], busy["now"])
            await asyncio.sleep(0.05)
            busy["now"] -= 1
            game = system.split("sobre ")[1].split(".")[0]
            return AIResult(_json(f"qué nivel en {game}"), 10, 10, self.model)

    kick = FakeKick()
    ctx, first = _ctx(settings, P([]), kick)
    accs = [first] + [ctx.db.upsert_account(i, f"acc{i}", b"x") for i in (2, 3, 4)]
    for a in accs:
        ctx.db.save_config(a, SessionConfig(channel_slug=f"canal{a}", game=f"juego{a}", require_approval=False))
    monkeypatch.setattr(sr.SessionRunner, "_sleep", lambda self, s: asyncio.sleep(0 if s == 8.0 else 5))
    mgr = SessionManager(ctx)

    async def go():
        for a in accs:
            await mgr.start(a)
        await asyncio.sleep(0.6)
        await mgr.stop_all()

    asyncio.run(go())
    assert busy["max"] == 4
    assert sorted((a, t) for a, _, t in kick.sent) == [(a, f"qué nivel en juego{a}") for a in accs]
    for a in accs:
        assert [m["channel_slug"] for m in ctx.db.recent_messages(a)] == [f"canal{a}"]


# ---------------------------------------------------------------- transcripción
class _Fake:
    def __init__(self, result):
        self.result, self.calls = result, 0

    async def prepare(self):
        self.calls += 100

    async def transcribe(self, audio, seconds):
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result, 0.0


def test_auto_transcriber_falls_back_and_rests():
    bad, good, local = _Fake(RuntimeError("x")), _Fake("nube"), _Fake("pc")
    t = tr.AutoTranscriber([("a", bad), ("b", good)], local)

    async def go():
        await t.prepare()
        return [(await t.transcribe(None, 20))[0] for _ in range(2)]

    assert asyncio.run(go()) == ["nube", "nube"]
    assert (bad.calls, good.calls, local.calls) == (1, 2, 0)   # la que falla descansa
    assert asyncio.run(tr.AutoTranscriber([("a", bad)], local).transcribe(None, 20))[0] == "pc"


def test_auto_transcriber_picks_pool_keys(settings):
    s = settings.model_copy(update={"transcriber": "auto"})
    e = [{"id": str(i), "provider": p, "key": "k" + p, "model": "m"}
         for i, p in enumerate(("openrouter", "openai", "gemini", "groq"))]
    t = tr.build_transcriber(s, e)
    assert [n for n, _ in t._clouds] == ["Groq", "Gemini", "OpenAI"]
    assert tr.build_transcriber(s, e, auto=False)._clouds == []       # la principal no transcribe
    assert tr.build_transcriber(s, [{**e[3], "enabled": False}])._clouds == []


def test_gemini_transcriber_sends_audio(settings, tmp_path):
    seen = {}

    async def create(**kw):
        seen.update(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="(nada)"))], usage=None)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    f = tmp_path / "a.wav"
    f.write_bytes(b"RIFF")
    s = settings.model_copy(update={"ai_provider": "gemini", "ai_model": "gemini-x"})
    assert asyncio.run(tr.GeminiTranscriber(s, client).transcribe(f, 20))[0] == ""
    part = seen["messages"][0]["content"][1]
    assert part["type"] == "input_audio" and part["input_audio"]["format"] == "wav" and seen["model"] == "gemini-x"


def test_local_whisper_steps_down_when_slow(settings):
    w = tr.LocalWhisper(settings)
    w._model = object()
    w._adapt(5)
    assert w._size == "small" and w._model is not None
    w._adapt(45)
    assert w._size == "base" and w._model is None
    w._adapt(45)
    w._adapt(45)
    assert w._size == "tiny"


# ---------------------------------------------------------------- costes y cierre
def test_openrouter_prices(settings, monkeypatch):
    monkeypatch.setattr(costs, "LIVE_PRICES", {})

    class Http:
        async def get(self, url, timeout):
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": [
                {"id": "a/b", "pricing": {"prompt": "0.00000008", "completion": "0.0000001"}},
                {"id": "auto", "pricing": {"prompt": "-1", "completion": "-1"}}, {"id": "raro"}]})

    asyncio.run(costs.load_openrouter_prices(Http()))
    assert costs.price_for(settings, "a/b") == (pytest.approx(0.08), pytest.approx(0.1), True)
    assert costs.price_for(settings, "auto")[2] is False


def test_lifecycle_detects_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle.faulthandler, "enable", lambda f: None)
    (tmp_path / "logs").mkdir()
    assert lifecycle.started(tmp_path) is False
    assert lifecycle.started(tmp_path) is True      # no hubo cierre entre medias
    lifecycle.stopped(tmp_path, "prueba")
    assert lifecycle.started(tmp_path) is False


def test_helpers_never_open_a_console():
    from app.quiet import child_flags

    assert child_flags(0) & 0x08000000
    assert child_flags(0x10) == 0x10      # si se pide una ventana a propósito, se respeta


def test_exit_from_panel(settings, monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from app import main

    asked = []
    monkeypatch.setattr(main, "request_exit", lambda: asked.append(1))
    with TestClient(main.create_app(settings), base_url="http://localhost:8421") as c:
        assert c.post("/api/exit").status_code == 403      # sin la cabecera del panel no se cierra
        assert c.post("/api/exit", headers={"X-KC": "1"}).json() == {"ok": True}
        time.sleep(0.6)
    assert asked == [1]


def test_messages_are_sent_without_manual_approval_by_default():
    assert SessionConfig().require_approval is False


def test_support_buttons_open_the_channel_per_account(settings, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main
    from app.db import Database

    opened = []

    def fake_open(url, profile):
        opened.append((url, profile))
        profile.mkdir(parents=True)
        return "Chrome"

    monkeypatch.setattr(main, "open_profile", fake_open)
    h = {"X-KC": "1"}
    with TestClient(main.create_app(settings), base_url="http://localhost:8421") as c:
        db = Database(settings.db_path)
        a = db.upsert_account(1, "uno", b"x")
        assert c.post(f"/api/accounts/{a}/open-channel", headers=h).status_code == 400   # sin canal
        db.save_config(a, SessionConfig(channel_slug="las-valijas"))
        r = c.post(f"/api/accounts/{a}/open-channel", headers=h).json()
        assert r["opened"] and r["first_time"]
        assert c.post("/api/accounts/99/open-channel", headers=h).status_code == 404
        db.close()
    assert opened == [("https://kick.com/las-valijas", settings.data_dir / "navegador" / str(a))]


def test_comments_are_short_and_do_not_read_the_screen():
    from app.ai.prompt import user_text

    for bad in ("Ahora en pantalla 0-0 con 2:36 en el reloj, a ver si arranca mejor",
                "Ese 1-0 con 1:49 sabe a gloria", "qué cosa " * 10):
        assert reject_reason(bad.strip())
    for good in ("uy qué golazo", "jajaja severo parce", "vamos con toda"):
        assert reject_reason(good) is None
    assert "palabras" in user_text("hola", [], "", "")


def test_two_accounts_in_one_channel_do_not_repeat_each_other(settings):
    kick = FakeKick()
    prov = FakeProvider([_json("uy qué golazo"), _json("uy que golazo"), _json("vamos con toda parce")])
    ctx, a = _ctx(settings, prov, kick)
    b = ctx.db.upsert_account(2, "amigo", b"x")
    ra, rb = _runner(ctx, a, require_approval=False), _runner(ctx, b, require_approval=False)

    async def go():
        await ra._cycle()
        await rb._cycle()
        await rb._cycle()

    asyncio.run(go())
    assert [(x, t) for x, _, t in kick.sent] == [(a, "uy qué golazo"), (b, "vamos con toda parce")]
    assert "uy qué golazo" in prov.calls[1][1]       # la segunda cuenta sabe lo que dijo la primera


def test_same_channel_can_be_allowed(settings):
    s = settings.model_copy(update={"allow_multiple_accounts_same_channel": True})
    ctx, a = _ctx(s, FakeProvider([]), FakeKick())
    b = ctx.db.upsert_account(2, "amigo", b"x")
    for i in (a, b):
        ctx.db.save_config(i, SessionConfig(channel_slug="mismo"))
    mgr = SessionManager(ctx)

    async def go():
        await mgr.start(a)
        await mgr.start(b)
        assert mgr.runners[a].running and mgr.runners[b].running
        await mgr.stop_all()

    asyncio.run(go())


def test_hourly_limit_tells_when_it_resumes_and_wakes_if_raised(settings, monkeypatch):
    import time

    ctx, a = _ctx(settings, FakeProvider([_json("vamos con toda")]), FakeKick())
    ctx.db.save_config(a, SessionConfig(channel_slug="c", max_per_hour=1))
    ctx.db.log_message(a, "c", "hola a todos", "sent")
    monkeypatch.setattr(sr, "StreamCapturer", lambda s, slug: FakeCapturer())
    mgr = SessionManager(ctx)

    async def go():
        await mgr.start(a)
        await asyncio.sleep(0.1)
        st = mgr.runners[a].status
        assert "sigue a las" in st.detail and st.next_run_at - time.time() > 3000
        mgr.apply_config(a, SessionConfig(channel_slug="c", max_per_hour=5))
        await asyncio.sleep(0.2)
        await mgr.stop_all()

    asyncio.run(go())
    assert [t for _, _, t in ctx.kick.sent] == ["vamos con toda"]
