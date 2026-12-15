"""Detección automática del proveedor y del modelo a partir de la API key (sin red: respx)."""
import asyncio

import httpx
import respx
from fastapi.testclient import TestClient

from app.ai import detect
from app.config import Settings
from app.main import create_app


def run(coro):
    return asyncio.run(coro)


async def _detect(key, provider=None):
    async with httpx.AsyncClient() as http:
        return await detect.detect(http, key, provider)


def test_candidates_by_prefix():
    assert detect.candidates("sk-ant-api03-x") == ["anthropic"]
    assert detect.candidates("sk-or-v1-x") == ["openrouter"]
    assert detect.candidates("gsk_x") == ["groq"]
    assert detect.candidates("xai-x") == ["xai"]
    assert detect.candidates("AIzaSyX") == ["gemini"]
    assert detect.candidates("sk-proj-x") == ["openai"]
    assert detect.candidates("sk-abc") == ["openai", "deepseek"]
    assert "mistral" in detect.candidates("abcdef0123456789")


@respx.mock
def test_groq_key_picks_fast_chat_model():
    respx.get("https://api.groq.com/openai/v1/models").mock(return_value=httpx.Response(200, json={"data": [
        {"id": "whisper-large-v3-turbo", "created": 30},
        {"id": "big-model-70b", "created": 20},
        {"id": "model-scout-17b", "created": 10},
        {"id": "model-guard-8b", "created": 40},
    ]}))
    d = run(_detect("gsk_test"))
    assert (d.provider, d.model) == ("groq", "model-scout-17b")
    assert "whisper-large-v3-turbo" not in d.models and "model-guard-8b" not in d.models


@respx.mock
def test_ambiguous_sk_key_falls_through_to_deepseek():
    openai = respx.get("https://api.openai.com/v1/models").mock(return_value=httpx.Response(401))
    respx.get("https://api.deepseek.com/models").mock(return_value=httpx.Response(200, json={"data": [
        {"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]}))
    d = run(_detect("sk-0123456789abcdef"))
    assert openai.called and d.provider == "deepseek" and d.model in d.models


@respx.mock
def test_openrouter_prefers_vision_and_skips_free():
    respx.get("https://openrouter.ai/api/v1/models").mock(return_value=httpx.Response(200, json={"data": [
        {"id": "a/text-mini", "created": 99, "architecture": {"input_modalities": ["text"]},
         "pricing": {"prompt": "0.0000001"}},
        {"id": "b/vision-flash:free", "created": 98, "architecture": {"input_modalities": ["text", "image"]},
         "pricing": {"prompt": "0"}},
        {"id": "c/vision-flash", "created": 97, "architecture": {"input_modalities": ["text", "image"]},
         "pricing": {"prompt": "0.0000003"}},
        {"id": "d/vision-large", "created": 96, "architecture": {"input_modalities": ["text", "image"]},
         "pricing": {"prompt": "0.000003"}},
    ]}))
    key = respx.get("https://openrouter.ai/api/v1/key").mock(return_value=httpx.Response(200, json={"data": {}}))
    assert run(_detect("sk-or-v1-test")).model == "c/vision-flash"
    # la lista de modelos es pública: una key falsa se rechaza por /key
    key.mock(return_value=httpx.Response(401))
    try:
        run(_detect("sk-or-v1-fake"))
        raise AssertionError("debería rechazar la key")
    except detect.KeyRejected:
        pass


def test_anthropic_key_uses_default_model(monkeypatch):
    # El SDK de Anthropic usa su propio cliente HTTP: se sustituye la llamada que lista modelos
    seen = {}

    async def fake(key):
        seen["key"] = key
        return [detect.ModelInfo("claude-opus-5-5"), detect.ModelInfo("claude-haiku-5-5")]

    monkeypatch.setattr(detect, "_anthropic_models", fake)
    d = run(_detect("sk-ant-api03-test"))
    assert (d.provider, d.model, seen["key"]) == ("anthropic", "claude-opus-5-5", "sk-ant-api03-test")


@respx.mock
def test_gemini_strips_models_prefix():
    respx.get("https://generativelanguage.googleapis.com/v1beta/openai/models").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "models/some-flash"}, {"id": "models/text-embedding"}]}))
    d = run(_detect("AIzaTest"))
    assert d.model == "some-flash" and d.models == ["some-flash"]


@respx.mock
def test_detect_endpoint(tmp_path):
    respx.get("https://api.groq.com/openai/v1/models").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "m-instant"}]}))
    respx.get("https://api.x.ai/v1/models").mock(return_value=httpx.Response(401))
    s = Settings(_env_file=None, kick_client_id="c", kick_client_secret="s", data_dir=tmp_path,
                 transcriber="none", update_check=False)
    with TestClient(create_app(s), base_url=f"http://localhost:{s.port}") as c:
        r = c.post("/api/setup/detect", headers={"X-KC": "1"}, json={"api_key": "gsk_abc"})
        assert r.status_code == 200 and r.json()["provider"] == "groq" and r.json()["model"] == "m-instant"
        r = c.post("/api/setup/detect", headers={"X-KC": "1"}, json={"api_key": "xai-bad"})
        assert r.status_code == 400 and "no es válida" in r.json()["detail"]


def test_never_picks_image_generators_and_gemini_is_not_mini():
    M = detect.ModelInfo
    models = [M("google/gemini-nano-banana-3", 99, True, image_out=True), M("x/otro-dibujante-flash", 98, True, image_out=True),
              M("google/gemini-9-pro", 97, True), M("google/gemini-3-flash", 10, True), M("google/gemini-3-flash:batch", 11, True)]
    assert detect.choose("openrouter", models) == "google/gemini-3-flash"
    assert [m.id for m in detect.chat_models(models)] == ["google/gemini-9-pro", "google/gemini-3-flash"]
