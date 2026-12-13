"""Proveedores de IA conocidos que exponen una API compatible con OpenAI (Chat Completions).

Fuentes (documentación oficial, revisada en diciembre de 2026):
- Gemini:     https://ai.google.dev/gemini-api/docs/openai
- Groq:       https://console.groq.com/docs/openai  (max_tokens obsoleto -> max_completion_tokens)
- OpenRouter: https://openrouter.ai/docs/quickstart
- Mistral:    https://docs.mistral.ai/capabilities/vision/  (image_url como texto plano)
- DeepSeek:   https://api-docs.deepseek.com/  (sin entrada de imagen documentada)
- xAI:        https://docs.x.ai
- Together:   https://docs.together.ai/docs/openai-api-compatibility
- Ollama:     https://docs.ollama.com/openai  (image_url como texto plano, key ignorada)
- LM Studio:  https://lmstudio.ai/docs/app/api/endpoints/openai

Lo que no está documentado (p. ej. el formato de imagen de algunos) no se da por hecho:
el cliente se adapta en tiempo de ejecución si el proveedor rechaza un formato o parámetro.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ImageFormat = Literal["object", "string"]
TokenParam = Literal["max_tokens", "max_completion_tokens"]


@dataclass(frozen=True)
class Preset:
    name: str
    label: str
    base_url: str | None          # None => la URL por defecto del SDK de OpenAI
    vision: bool = True           # False => se envía solo texto (transcripción + título)
    image_format: ImageFormat = "object"
    token_param: TokenParam = "max_tokens"
    local: bool = False           # corre en tu PC: sin coste por token
    default_key: str = ""         # algunos servidores locales exigen una key, pero la ignoran
    transcription: bool = False   # ofrece /audio/transcriptions compatible con OpenAI
    default_transcribe_model: str = ""


PRESETS: dict[str, Preset] = {
    p.name: p
    for p in (
        Preset("openai", "OpenAI", None, token_param="max_completion_tokens",
               transcription=True, default_transcribe_model="whisper-1"),
        Preset("gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/"),
        Preset("groq", "Groq", "https://api.groq.com/openai/v1", token_param="max_completion_tokens",
               transcription=True, default_transcribe_model="whisper-large-v3-turbo"),
        Preset("openrouter", "OpenRouter", "https://openrouter.ai/api/v1"),
        Preset("mistral", "Mistral", "https://api.mistral.ai/v1", image_format="string"),
        Preset("deepseek", "DeepSeek", "https://api.deepseek.com", vision=False),
        Preset("xai", "xAI (Grok)", "https://api.x.ai/v1"),
        Preset("together", "Together AI", "https://api.together.ai/v1", transcription=True),
        Preset("ollama", "Ollama (local)", "http://localhost:11434/v1/", image_format="string",
               local=True, default_key="ollama", transcription=True),
        Preset("lmstudio", "LM Studio (local)", "http://localhost:1234/v1", local=True,
               default_key="lm-studio"),
        Preset("custom", "Compatible con OpenAI (personalizado)", None),
    )
}

PROVIDER_NAMES = ("anthropic", *PRESETS.keys())
