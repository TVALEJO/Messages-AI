"""Proveedores de IA con visión. Cada uno devuelve un AIResult."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

from ..config import Settings

log = logging.getLogger(__name__)

# Modelos que aceptan el parámetro server-side `fallbacks` (ver docs de Anthropic)
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}


@dataclass
class AIResult:
    text: str
    input_tokens: int
    output_tokens: int
    model: str
    refused: bool = False


class VisionProvider(Protocol):
    model: str

    async def generate(self, system: str, user_text: str, frame_b64: str | None) -> AIResult: ...


class AnthropicProvider:
    def __init__(self, s: Settings) -> None:
        import anthropic

        self._client = anthropic.AsyncAnthropic(api_key=s.anthropic_api_key.get_secret_value(), timeout=60.0)
        self.model = s.anthropic_model
        self._effort = s.anthropic_effort

    async def generate(self, system: str, user_text: str, frame_b64: str | None) -> AIResult:
        content: list[dict] = []
        if frame_b64:
            content.append(
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": frame_b64}}
            )
        content.append({"type": "text", "text": user_text})
        kwargs: dict = dict(
            model=self.model,
            max_tokens=4000,  # incluye el razonamiento interno; la respuesta visible es corta
            system=system,
            output_config={"effort": self._effort},
            messages=[{"role": "user", "content": content}],
        )
        if self.model in _FALLBACK_MODELS:
            # Si el modelo declina por sus clasificadores, la API reintenta con otro modelo.
            resp = await self._client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
            )
        else:
            resp = await self._client.messages.create(**kwargs)
        if resp.stop_reason == "refusal":
            return AIResult("", resp.usage.input_tokens, resp.usage.output_tokens, resp.model, refused=True)
        text = "".join(b.text for b in resp.content if b.type == "text")
        return AIResult(text, resp.usage.input_tokens, resp.usage.output_tokens, resp.model)


class OpenAIProvider:
    def __init__(self, s: Settings) -> None:
        from openai import AsyncOpenAI

        self._client = AsyncOpenAI(api_key=s.openai_api_key.get_secret_value(), timeout=60.0)
        self.model = s.openai_vision_model

    async def generate(self, system: str, user_text: str, frame_b64: str | None) -> AIResult:
        content: list[dict] = [{"type": "text", "text": user_text}]
        if frame_b64:
            content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{frame_b64}", "detail": "low"}}
            )
        resp = await self._client.chat.completions.create(
            model=self.model,
            max_tokens=300,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": content}],
        )
        text = resp.choices[0].message.content or ""
        u = resp.usage
        return AIResult(text, u.prompt_tokens if u else 0, u.completion_tokens if u else 0, self.model)


def build_provider(s: Settings) -> VisionProvider:
    return AnthropicProvider(s) if s.ai_provider == "anthropic" else OpenAIProvider(s)
