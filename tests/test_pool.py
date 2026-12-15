"""Pool de API keys: sin duplicados, rotación automática, key principal y gestor desde el panel."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import user_settings
from app.ai import detect, pool
from app.ai.providers import AIResult
from app.config import Settings, load_settings
from app.main import create_app

H = {"X-KC": "1"}


def run(coro):
    return asyncio.run(coro)


class HTTPErr(Exception):
    def __init__(self, code, msg="error"):
        super().__init__(msg)
        self.status_code = code


class Fake:
    local = False

    def __init__(self, name, fail=None):
        self.label, self.model, self.fail, self.calls = name, f"model-{name}", fail, 0

    async def generate(self, system, user_text, frame_b64):
        self.calls += 1
        if self.fail:
            raise self.fail
        return AIResult(f"hola de {self.label}", 10, 5, self.model)


def pooled(*fakes, auto=True):
    pool.HEALTH.clear()
    return pool.PooledProvider([pool.Member(pool.new_entry("groq", f"gsk_{f.label}"), f) for f in fakes], auto)


def test_failover_skips_broken_key_and_rests_it():
    bad, good = Fake("a", HTTPErr(429)), Fake("b")
    p = pooled(bad, good)
    texts = {run(p.generate("s", "u", None)).text for _ in range(4)}
    assert texts == {"hola de b"}
    assert bad.calls == 1  # tras fallar descansa y no se vuelve a probar enseguida
    h = pool.health(p.members[0].entry["id"])
    assert h.cooling() > 0 and h.last_error == "Límite de uso alcanzado"
    assert p.model == "model-b"


def test_round_robin_spreads_requests():
    a, b, c = Fake("a"), Fake("b"), Fake("c")
    p = pooled(a, b, c)
    for _ in range(6):
        run(p.generate("s", "u", None))
    assert (a.calls, b.calls, c.calls) == (2, 2, 2)


def test_auto_off_uses_only_primary_and_does_not_fail_over():
    a, b = Fake("a", HTTPErr(401)), Fake("b")
    p = pooled(a, b, auto=False)
    with pytest.raises(HTTPErr):
        run(p.generate("s", "u", None))
    assert b.calls == 0


def test_request_errors_are_not_retried_on_other_keys():
    a, b = Fake("a", HTTPErr(400, "bad image")), Fake("b")
    p = pooled(a, b)
    p._turn = iter([0])
    with pytest.raises(HTTPErr):
        run(p.generate("s", "u", None))
    assert b.calls == 0


def test_all_keys_failing_gives_clear_message():
    p = pooled(Fake("a", HTTPErr(402)), Fake("b", HTTPErr(503)))
    with pytest.raises(RuntimeError, match="Ninguna key del pool"):
        run(p.generate("s", "u", None))


def test_classify():
    assert pool.classify(HTTPErr(429, "insufficient_quota"))[0] == "Sin saldo o cuota agotada"
    assert pool.classify(HTTPErr(401))[1] == 1800
    assert pool.classify(type("APIConnectionError", (Exception,), {})()) is not None
    assert pool.classify(HTTPErr(400)) is None


def test_duplicates_are_rejected():
    e = pool.new_entry("groq", "gsk_same")
    with pytest.raises(pool.DuplicateKey, match="Esta API ya existe en el pool"):
        pool.add([e], pool.new_entry("openai", " gsk_same "))
    # dos servidores locales distintos sí caben; el mismo dos veces no
    o1 = pool.new_entry("ollama", "", base_url="http://localhost:11434/v1")
    o2 = pool.new_entry("ollama", "", base_url="http://192.168.1.5:11434/v1")
    entries = pool.add([o1], o2)
    with pytest.raises(pool.DuplicateKey):
        pool.add(entries, pool.new_entry("ollama", "", base_url="http://localhost:11434/v1/"))


def test_migrates_single_key_from_older_versions(tmp_path):
    s = Settings(_env_file=None, data_dir=tmp_path)
    k = s.token_encryption_key.get_secret_value()
    user_settings.save(tmp_path, k, {"ai_provider": "groq", "ai_api_key": "gsk_old", "ai_model": "m"})
    assert pool.migrate(tmp_path, k)
    entries, auto = pool.load(tmp_path, k)
    assert [(e["provider"], e["key"], e["model"]) for e in entries] == [("groq", "gsk_old", "m")] and auto
    assert not pool.migrate(tmp_path, k)


def _app(tmp_path):
    s = Settings(_env_file=None, kick_client_id="cid", kick_client_secret="cs", data_dir=tmp_path,
                 transcriber="none", update_check=False)
    return s, TestClient(create_app(s), base_url=f"http://localhost:{s.port}")


def test_pool_manager_endpoints(tmp_path, monkeypatch):
    calls = []

    async def fake_detect(http, key, provider=None, base_url=""):
        calls.append(key)
        if key.startswith("bad"):
            raise detect.KeyRejected("no")
        prov = provider or ("groq" if key.startswith("gsk_") else "openai")
        return detect.Detection(prov, prov.title(), f"{prov}-fast", [f"{prov}-fast", f"{prov}-big"])

    monkeypatch.setattr(detect, "detect", fake_detect)
    s, client = _app(tmp_path)
    with client as c:
        r = c.post("/api/ai/pool", headers=H, json={"api_key": "gsk_one"})
        assert r.status_code == 200, r.text
        first = r.json()["added"]
        assert r.json()["model"] == "groq-fast" and r.json()["entries"][0]["primary"]
        assert c.get("/api/status").json()["setup"]["ai_ready"]

        # la misma key otra vez: error inmediato, sin llamar al proveedor
        n = len(calls)
        r = c.post("/api/ai/pool", headers=H, json={"api_key": "  gsk_one "})
        assert r.status_code == 409 and r.json()["detail"] == "Esta API ya existe en el pool"
        assert len(calls) == n

        assert c.post("/api/ai/pool", headers=H, json={"api_key": "bad-key"}).status_code == 400
        r = c.post("/api/ai/pool", headers=H, json={"api_key": "sk-two", "label": "Respaldo"})
        second = r.json()["added"]
        body = c.get("/api/ai/pool").json()
        assert [e["id"] for e in body["entries"]] == [first, second] and body["auto"]
        assert body["entries"][1]["key"] == "sk-two"[:2] + "..." + "sk-two"[-2:]
        assert "sk-two" not in str(body)  # nunca se devuelve la key completa
        st = c.get("/api/status").json()
        assert st["pool"] == {"size": 2, "auto": True}

        # hacer principal la segunda: pasa a los ajustes normales
        c.patch(f"/api/ai/pool/{second}", headers=H, json={"primary": True, "model": "openai-big"})
        assert load_settings(_env_file=None, data_dir=tmp_path).resolved_ai_key() == "sk-two"
        assert c.put("/api/ai/pool/settings", headers=H, json={"auto": False}).json()["auto"] is False
        assert c.get("/api/status").json()["pool"] == {"size": 2, "auto": False}

        # desactivar todas: la IA queda sin configurar
        for i in (first, second):
            c.patch(f"/api/ai/pool/{i}", headers=H, json={"enabled": False})
        assert not c.get("/api/status").json()["setup"]["ai_ready"]
        c.patch(f"/api/ai/pool/{first}", headers=H, json={"enabled": True})
        assert c.get("/api/status").json()["setup"]["ai_ready"]

        assert c.delete(f"/api/ai/pool/{second}", headers=H).status_code == 200
        assert c.delete(f"/api/ai/pool/{second}", headers=H).status_code == 404
        assert c.get(f"/api/ai/pool/{first}/models").json()["models"] == ["groq-fast", "groq-big"]
    raw = (tmp_path / "user_settings.json").read_text(encoding="utf-8")
    assert "gsk_one" not in raw and "sk-two" not in raw  # cifradas en disco


def test_old_ai_form_feeds_the_pool_without_duplicates(tmp_path):
    s, client = _app(tmp_path)
    with client as c:
        for model in ("m", "m2"):
            assert c.put("/api/setup/ai", headers=H, json={"provider": "groq", "api_key": "gsk-test",
                                                           "model": model, "transcriber": "none"}).status_code == 200
        entries = c.get("/api/ai/pool").json()["entries"]
        assert len(entries) == 1 and entries[0]["model"] == "m2"
        r = c.put("/api/setup/transcriber", headers=H, json={"transcriber": "nada"})
        assert r.status_code == 400


def test_saved_image_model_is_replaced_at_startup(tmp_path, monkeypatch):
    async def fake_detect(http, key, provider=None, base_url=""):
        return detect.Detection(provider, "OpenRouter", "x/chat-flash", ["x/chat-flash"])

    monkeypatch.setattr(detect, "detect", fake_detect)
    s, client = _app(tmp_path)
    k = s.token_encryption_key.get_secret_value()
    pool.save(tmp_path, k, [pool.new_entry("openrouter", "sk-or-a", "google/gemini-nano-banana-3"),
                            pool.new_entry("openrouter", "sk-or-b", "elegido/por-mi")])
    with client as c:
        assert [e["model"] for e in c.get("/api/ai/pool").json()["entries"]] == ["x/chat-flash", "elegido/por-mi"]
