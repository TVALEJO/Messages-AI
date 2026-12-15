"""Proveedores de IA con visión. Cada uno devuelve un AIResult.

- AnthropicProvider: SDK oficial de Anthropic (Claude).
- OpenAICompatProvider: cualquier API compatible con OpenAI Chat Completions (OpenAI, Gemini,
  Groq, OpenRouter, Mistral, DeepSeek, xAI, Together, Ollama, LM Studio o una URL propia).
  Se adapta solo a las diferencias entre proveedores: si uno rechaza el parámetro de tokens
  o el formato de imagen, reintenta con la alternativa y la recuerda; si no acepta imágenes,
  sigue solo con texto.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Protocol

from ..config import Settings
from .presets import PRESETS

log = logging.getLogger(__name__)

# Modelos que aceptan el parámetro server-side `fallbacks` (ver docs de Anthropic)
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}
_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)  # modelos de razonamiento locales (Ollama…)
_IMAGE_HINTS = ("image", "vision", "multimodal", "content", "url", "input_image")


@dataclass
class AIResult:
    text: str
    input_tokens: int
    output_tokens: int
    model: str
    refused: bool = False
    cost: float | None = None   # coste real en USD, si el proveedor lo devuelve (OpenRouter)


class VisionProvider(Protocol):
    model: str
    label: str
    local: bool

    async def generate(self, system: str, user_text: str, frame_b64: str | None) -> AIResult: ...


class AnthropicProvider:
    label = "Anthropic (Claude)"
    local = False

    def __init__(self, s: Settings) -> None:
        import anthropic

        self._client = anthropic.AsyncAnthropic(api_key=s.resolved_ai_key(), timeout=60.0)
        self.model = s.resolved_ai_model()
        self._effort = s.anthropic_effort
        self._vision = s.resolved_ai_vision()

    async def generate(self, system: str, user_text: str, frame_b64: str | None) -> AIResult:
        content: list[dict] = []
        if frame_b64 and self._vision:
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


class OpenAICompatProvider:
    def __init__(self, s: Settings, client: Any | None = None) -> None:
        preset = PRESETS[s.ai_provider]
        self.label = preset.label
        self.local = preset.local
        self.model = s.resolved_ai_model()
        self.base_url = s.resolved_ai_base_url()
        self._vision = s.resolved_ai_vision()
        self._image_format = preset.image_format
        self._token_param = preset.token_param
        self._max_tokens = s.ai_max_output_tokens
        if client is None:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(api_key=s.resolved_ai_key(), base_url=self.base_url, timeout=60.0)
        self._client = client

    def _image_part(self, frame_b64: str) -> dict:
        url = f"data:image/jpeg;base64,{frame_b64}"
        if self._image_format == "string":
            return {"type": "image_url", "image_url": url}
        return {"type": "image_url", "image_url": {"url": url}}

    def _messages(self, system: str, user_text: str, frame_b64: str | None) -> list[dict]:
        if frame_b64 and self._vision:
            user: Any = [{"type": "text", "text": user_text}, self._image_part(frame_b64)]
        else:
            user = user_text
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    async def generate(self, system: str, user_text: str, frame_b64: str | None) -> AIResult:
        import openai

        tried_token_swap = tried_image_swap = False
        for _ in range(4):
            kwargs = {
                "model": self.model,
                "messages": self._messages(system, user_text, frame_b64),
                self._token_param: self._max_tokens,
            }
            try:
                resp = await self._client.chat.completions.create(**kwargs)
            except (openai.BadRequestError, openai.UnprocessableEntityError) as exc:
                msg = str(exc).lower()
                if not tried_token_swap and ("max_tokens" in msg or "max_completion_tokens" in msg):
                    tried_token_swap = True
                    self._token_param = (
                        "max_tokens" if self._token_param == "max_completion_tokens" else "max_completion_tokens"
                    )
                    log.info("[%s] el proveedor rechaza el parámetro de tokens; uso %s", self.label, self._token_param)
                    continue
                if frame_b64 and self._vision and any(h in msg for h in _IMAGE_HINTS):
                    if not tried_image_swap:
                        tried_image_swap = True
                        self._image_format = "string" if self._image_format == "object" else "object"
                        log.info("[%s] reintento con formato de imagen '%s'", self.label, self._image_format)
                        continue
                    self._vision = False
                    log.warning("[%s] el modelo '%s' no acepta imágenes; sigo solo con texto", self.label, self.model)
                    continue
                raise
            return self._parse(resp)
        raise RuntimeError(f"{self.label}: el proveedor rechazó todas las variantes de la petición")

    def _parse(self, resp: Any) -> AIResult:
        if not getattr(resp, "choices", None):
            raise RuntimeError(f"{self.label}: respuesta sin 'choices'")
        content = resp.choices[0].message.content or ""
        if isinstance(content, list):  # algunos proveedores devuelven partes
            content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
        text = _THINK_RE.sub("", content).strip()
        u = getattr(resp, "usage", None)
        tin = getattr(u, "prompt_tokens", 0) or 0
        tout = getattr(u, "completion_tokens", 0) or 0
        cost = getattr(u, "cost", None) if "openrouter.ai" in (self.base_url or "") else None
        return AIResult(text, tin, tout, getattr(resp, "model", None) or self.model,
                        cost=float(cost) if isinstance(cost, (int, float)) else None)


def build_provider(s: Settings) -> VisionProvider:
    if s.ai_provider == "anthropic":
        return AnthropicProvider(s)
    return OpenAICompatProvider(s)
