"""Proveedores de IA compatibles con OpenAI: configuración y adaptación automática."""
import asyncio
from types import SimpleNamespace

import httpx
import openai
import pytest

from app.ai import costs
from app.ai.presets import PRESETS
from app.ai.providers import AnthropicProvider, OpenAICompatProvider, build_provider
from app.config import Settings
from app.media.transcribe import OpenAICompatTranscriber


def _s(settings, **kw):
    return settings.model_copy(update=kw)


def _bad_request(msg):
    resp = httpx.Response(400, request=httpx.Request("POST", "http://test/v1/chat/completions"))
    return openai.BadRequestError(msg, response=resp, body={"error": {"message": msg}})


class FakeCompletions:
    def __init__(self, behaviours):
        self.behaviours = list(behaviours)   # excepción o texto por llamada
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        b = self.behaviours.pop(0)
        if isinstance(b, Exception):
            raise b
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=b))],
            usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=50),
            model=kwargs["model"],
        )


def _provider(settings, behaviours, **kw):
    comp = FakeCompletions(behaviours)
    client = SimpleNamespace(chat=SimpleNamespace(completions=comp))
    return OpenAICompatProvider(_s(settings, **kw), client=client), comp


def _gen(p, frame="QUJD"):
    return asyncio.run(p.generate("sys", "texto", frame))


@pytest.mark.parametrize("name", [n for n in PRESETS if n != "custom"])
def test_every_preset_resolves(settings, name):
    s = _s(settings, ai_provider=name, ai_api_key=__import__("pydantic").SecretStr("k"), ai_model="m")
    assert s.missing_required() == []
    assert s.resolved_ai_base_url() == PRESETS[name].base_url
    assert isinstance(build_provider(s), OpenAICompatProvider)


def test_required_fields(settings):
    s = _s(settings, ai_provider="groq")
    missing = " ".join(s.missing_required())
    assert "AI_API_KEY" in missing and "AI_MODEL" in missing
    s = _s(settings, ai_provider="custom", ai_model="m", ai_api_key=__import__("pydantic").SecretStr("k"))
    assert any("AI_BASE_URL" in m for m in s.missing_required())
    # Locales no necesitan key real
    s = _s(settings, ai_provider="ollama", ai_model="llava")
    assert s.missing_required() == [] and s.resolved_ai_key() == "ollama"


def test_legacy_config_still_works(tmp_path):
    s = Settings(_env_file=None, kick_client_id="c", kick_client_secret="s", token_encryption_key="x",
                 ai_provider="openai", openai_api_key="sk-old", transcriber="openai", data_dir=tmp_path)
    assert s.resolved_ai_key() == "sk-old" and s.resolved_ai_model() == "gpt-4o-mini"
    assert s.resolved_transcribe_key() == "sk-old" and s.resolved_transcribe_model() == "whisper-1"
    assert s.missing_required() == []
    a = Settings(_env_file=None, anthropic_api_key="k", data_dir=tmp_path)
    assert a.resolved_ai_model() == "claude-opus-5-5"
    assert isinstance(build_provider(a), AnthropicProvider)


def test_image_object_format_and_token_param(settings):
    p, comp = _provider(settings, ["hola"], ai_provider="groq", ai_model="m")
    assert _gen(p).text == "hola"
    call = comp.calls[0]
    assert "max_completion_tokens" in call and "max_tokens" not in call
    part = call["messages"][1]["content"][1]
    assert part == {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}


def test_mistral_uses_string_image(settings):
    p, comp = _provider(settings, ["ok"], ai_provider="mistral", ai_model="m")
    _gen(p)
    assert comp.calls[0]["messages"][1]["content"][1]["image_url"] == "data:image/jpeg;base64,QUJD"
    assert "max_tokens" in comp.calls[0]


def test_deepseek_sends_text_only(settings):
    p, comp = _provider(settings, ["ok"], ai_provider="deepseek", ai_model="m")
    _gen(p)
    assert comp.calls[0]["messages"][1]["content"] == "texto"


def test_adapts_token_param(settings):
    p, comp = _provider(settings, [_bad_request("Unsupported parameter: 'max_tokens'"), "ok"],
                        ai_provider="gemini", ai_model="m")
    assert _gen(p).text == "ok"
    assert "max_completion_tokens" in comp.calls[1]
    _ = p  # la preferencia se recuerda para la siguiente llamada
    comp.behaviours.append("again")
    _gen(p)
    assert "max_completion_tokens" in comp.calls[2]


def test_adapts_image_format_then_drops_vision(settings):
    p, comp = _provider(settings, [_bad_request("invalid image_url"), _bad_request("image input not supported"), "ok"],
                        ai_provider="xai", ai_model="m")
    assert _gen(p).text == "ok"
    assert comp.calls[1]["messages"][1]["content"][1]["image_url"] == "data:image/jpeg;base64,QUJD"
    assert comp.calls[2]["messages"][1]["content"] == "texto"


def test_unrelated_error_is_raised(settings):
    p, _ = _provider(settings, [_bad_request("model not found")], ai_provider="openrouter", ai_model="m")
    with pytest.raises(openai.BadRequestError):
        _gen(p)


def test_think_blocks_stripped_and_local_cost_zero(settings):
    p, _ = _provider(settings, ["<think>razono…</think> buena jugada"], ai_provider="ollama", ai_model="m")
    r = _gen(p)
    assert r.text == "buena jugada"
    assert p.local and costs.cost_of(settings, r.model, r.input_tokens, r.output_tokens, local=True) == 0
    est = costs.estimate_hourly(settings, "llama-lo-que-sea", 60, 120, 10)
    assert est["price_known"] is False


def test_groq_transcriber_defaults(settings, tmp_path):
    s = _s(settings, transcriber="groq", transcribe_api_key=__import__("pydantic").SecretStr("gk"))
    assert s.resolved_transcribe_model() == "whisper-large-v3-turbo"
    assert s.resolved_transcribe_base_url() == "https://api.groq.com/openai/v1"
    calls = []

    async def create(**kw):
        calls.append(kw)
        return SimpleNamespace(text=" hola chat ")

    client = SimpleNamespace(audio=SimpleNamespace(transcriptions=SimpleNamespace(create=create)))
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF....")
    text, cost = asyncio.run(OpenAICompatTranscriber(s, client=client).transcribe(audio, 20))
    assert text == "hola chat" and cost == 0 and calls[0]["model"] == "whisper-large-v3-turbo"
