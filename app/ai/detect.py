"""Detecta el proveedor de una API key y elige un modelo, sin que el usuario escriba nada.

1. Por el inicio de la key se deduce a qué proveedor puede pertenecer (`sk-ant-` Anthropic,
   `sk-or-` OpenRouter, `gsk_` Groq, `xai-` xAI, `AIza` Gemini...). Solo se prueba contra
   esos candidatos: la key nunca se envía a proveedores que no encajan.
2. Se confirma pidiendo la lista de modelos al proveedor (GET /models en los compatibles con
   OpenAI; `models.list()` del SDK de Anthropic). Si responde, la key es suya y válida.
3. De esa lista real se elige un modelo de chat rápido; el usuario puede cambiarlo.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

import httpx

from .presets import PRESETS

log = logging.getLogger(__name__)

ANTHROPIC_DEFAULT = "claude-opus-5-5"

# Proveedores cuyas keys no tienen un prefijo propio documentado
_NO_PREFIX = ["mistral", "together", "deepseek"]


def candidates(key: str) -> list[str]:
    """Proveedores a probar, en orden, según el formato de la key."""
    k = key.strip()
    if k.startswith("sk-ant-"):
        return ["anthropic"]
    if k.startswith("sk-or-"):
        return ["openrouter"]
    if k.startswith("gsk_"):
        return ["groq"]
    if k.startswith("xai-"):
        return ["xai"]
    if k.startswith("AIza"):
        return ["gemini"]
    if k.startswith(("sk-proj-", "sk-svcacct-", "sk-admin-")):
        return ["openai"]
    if k.startswith("sk-"):
        return ["openai", "deepseek"]
    return list(_NO_PREFIX)


@dataclass
class ModelInfo:
    id: str
    created: int = 0
    vision: bool | None = None          # None = el proveedor no lo indica
    price_in: float | None = None       # USD por token de entrada, si el proveedor lo indica
    image_out: bool = False             # genera imágenes: no sirve para comentar


@dataclass
class Detection:
    provider: str
    label: str
    model: str
    models: list[str] = field(default_factory=list)

    def public(self) -> dict:
        return {"provider": self.provider, "label": self.label, "model": self.model, "models": self.models}


class KeyRejected(Exception):
    pass


# ----------------------------------------------------------------------- listar modelos
async def list_models(http: httpx.AsyncClient, provider: str, key: str, base_url: str = "") -> list[ModelInfo]:
    """Modelos que esta key puede usar. Lanza KeyRejected si el proveedor no la acepta."""
    if provider == "anthropic":
        return await _anthropic_models(key)
    preset = PRESETS.get(provider)
    base = (base_url or (preset.base_url if preset else None) or "https://api.openai.com/v1").rstrip("/")
    key = key or (preset.default_key if preset else "")
    try:
        r = await http.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"}, timeout=15)
    except httpx.HTTPError as exc:
        raise KeyRejected(f"{provider}: sin conexión ({type(exc).__name__})") from exc
    if r.status_code != 200:
        raise KeyRejected(f"{provider}: {r.status_code}")
    if provider == "openrouter":
        # Su lista de modelos es pública: la key se valida aparte (GET /key)
        try:
            kr = await http.get(f"{base}/key", headers={"Authorization": f"Bearer {key}"}, timeout=15)
        except httpx.HTTPError as exc:
            raise KeyRejected(f"{provider}: sin conexión ({type(exc).__name__})") from exc
        if kr.status_code != 200:
            raise KeyRejected(f"{provider}: key {kr.status_code}")
    try:
        data = r.json()
    except ValueError as exc:
        raise KeyRejected(f"{provider}: respuesta no válida") from exc
    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        items = data.get("models", []) if isinstance(data, dict) else []
    out = []
    for m in items:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        mid = str(m["id"]).removeprefix("models/")  # Gemini devuelve "models/<nombre>"
        arch = m.get("architecture") or {}
        mods = arch.get("input_modalities")
        price = (m.get("pricing") or {}).get("prompt")
        out.append(ModelInfo(
            id=mid,
            created=int(m.get("created") or 0),
            vision=("image" in mods) if isinstance(mods, list) else None,
            price_in=float(price) if price not in (None, "") else None,
            image_out="image" in (arch.get("output_modalities") or []),
        ))
    if not out:
        raise KeyRejected(f"{provider}: no hay modelos disponibles")
    return out


async def _anthropic_models(key: str) -> list[ModelInfo]:
    import anthropic

    client = anthropic.AsyncAnthropic(api_key=key, timeout=15.0, max_retries=0)
    try:
        return [ModelInfo(id=m.id) async for m in client.models.list()]
    except anthropic.APIError as exc:
        raise KeyRejected(f"anthropic: {getattr(exc, 'status_code', '')} {type(exc).__name__}") from exc
    finally:
        await client.close()


# ----------------------------------------------------------------------- elegir modelo
_NOT_CHAT = re.compile(
    r"embed|whisper|tts|audio|transcri|speech|dall-e|image|banana|:batch|moderation|guard|realtime|"
    r"rerank|davinci|babbage|instruct|veo|aqa|search|computer-use|ocr|codestral|sora|lyria|robotics",
    re.I,
)
# «mini» como palabra propia: si no, también coincide con «gemini»
_IMAGE_GEN = re.compile(r"banana|image|dall-e", re.I)
_FAST = re.compile(r"flash|(?<!ge)mini|haiku|small|lite|fast|scout|turbo", re.I)
_UNSTABLE = re.compile(r"preview|exp|beta|alpha|test", re.I)


def generates_images(model: str) -> bool:
    return bool(_IMAGE_GEN.search(model))


def chat_models(models: list[ModelInfo]) -> list[ModelInfo]:
    return [m for m in models if not m.image_out and not _NOT_CHAT.search(m.id)] or models


def choose(provider: str, models: list[ModelInfo]) -> str:
    """Modelo recomendado: el predeterminado en Anthropic; si no, uno de chat rápido y estable,
    con visión si el proveedor lo indica, y el más reciente (o el más barato) entre ellos."""
    ids = {m.id for m in models}
    if provider == "anthropic":
        return ANTHROPIC_DEFAULT if ANTHROPIC_DEFAULT in ids or not ids else sorted(ids)[0]
    pool = chat_models(models)
    with_vision = [m for m in pool if m.vision]
    if with_vision:
        pool = with_vision
    paid = [m for m in pool if not m.id.endswith(":free")]  # OpenRouter: los gratis tienen límites estrictos
    pool = paid or pool

    def score(m: ModelInfo) -> tuple:
        name = m.id.lower()
        fast = bool(_FAST.search(name))
        stable = not _UNSTABLE.search(name)
        cheap = -(m.price_in if m.price_in is not None else 0.0)
        return (fast, stable, m.created, cheap, -len(name))

    return max(pool, key=score).id


# ----------------------------------------------------------------------- todo junto
async def detect(http: httpx.AsyncClient, key: str, provider: str | None = None,
                 base_url: str = "") -> Detection:
    """Prueba la key contra los proveedores posibles y devuelve el primero que la acepta."""
    tried = []
    for name in ([provider] if provider else candidates(key)):
        try:
            models = await list_models(http, name, key, base_url)
        except KeyRejected as exc:
            tried.append(str(exc))
            continue
        label = "Anthropic (Claude)" if name == "anthropic" else PRESETS[name].label if name in PRESETS else name
        ids = sorted({m.id for m in chat_models(models)})
        return Detection(name, label, choose(name, models), ids)
    raise KeyRejected("; ".join(tried) or "sin candidatos")
