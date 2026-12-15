"""Estimación de coste. Precios USD por millón de tokens (input, output).

Valores de las tablas públicas a fecha de escritura. Para cualquier otro modelo, pon su
precio en AI_PRICE_INPUT_PER_MTOK / AI_PRICE_OUTPUT_PER_MTOK; si no, se usa una estimación
conservadora y la interfaz lo marca como "precio aproximado". Los proveedores locales
(Ollama, LM Studio) cuestan 0.
"""
from __future__ import annotations

import logging

from ..config import Settings

log = logging.getLogger(__name__)

PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
    "gpt-4o-mini": (0.15, 0.60),
}
UNKNOWN_PRICE = (5.0, 25.0)
LIVE_PRICES: dict[str, tuple[float, float]] = {}   # precios reales publicados por OpenRouter
OPENROUTER_MODELS = "https://openrouter.ai/api/v1/models"


async def load_openrouter_prices(http) -> None:
    """Lee los precios públicos de OpenRouter (USD por token) para no usar el precio genérico."""
    try:
        resp = await http.get(OPENROUTER_MODELS, timeout=20)
        resp.raise_for_status()
        for m in resp.json().get("data") or []:
            p = m.get("pricing") or {}
            try:
                pin, pout = float(p["prompt"]) * 1e6, float(p["completion"]) * 1e6
            except (KeyError, TypeError, ValueError):
                continue
            if pin >= 0 and pout >= 0:  # -1 = precio variable (enrutadores automáticos)
                LIVE_PRICES[m["id"]] = (pin, pout)
    except Exception as exc:  # noqa: BLE001 - sin precios se sigue con la estimación conservadora
        log.info("No se pudieron leer los precios de OpenRouter: %s", exc)

# Supuestos para la estimación previa (por comentario generado)
EST_INPUT_TOKENS = 2200   # system + transcripción + 1 imagen ~768px
EST_OUTPUT_TOKENS = 600   # incluye razonamiento interno (thinking) a esfuerzo bajo


def price_for(s: Settings, model: str, local: bool = False) -> tuple[float, float, bool]:
    """Devuelve (precio_in, precio_out, precio_conocido)."""
    if local:
        return 0.0, 0.0, True
    if s.ai_price_input_per_mtok is not None and s.ai_price_output_per_mtok is not None:
        return s.ai_price_input_per_mtok, s.ai_price_output_per_mtok, True
    if model in LIVE_PRICES:
        return (*LIVE_PRICES[model], True)
    if model in PRICES:
        return (*PRICES[model], True)
    return (*UNKNOWN_PRICE, False)


def cost_of(s: Settings, model: str, tin: int, tout: int, local: bool = False) -> float:
    pin, pout, _ = price_for(s, model, local)
    return tin / 1e6 * pin + tout / 1e6 * pout


def estimate_hourly(s: Settings, model: str, min_interval: int, max_interval: int, max_per_hour: int,
                    local: bool = False) -> dict:
    floor = s.min_interval_floor_seconds
    avg = (max(min_interval, floor) + max(max_interval, floor)) / 2
    calls = min(3600 / max(avg, 1), max_per_hour * 1.5)  # ~1.5x por los ciclos que acaban en SKIP
    per_call = cost_of(s, model, EST_INPUT_TOKENS, EST_OUTPUT_TOKENS, local)
    transcribe = s.capture_seconds / 60 * s.resolved_transcribe_price() if s.transcriber not in ("auto", "local", "none") else 0.0
    _, _, known = price_for(s, model, local)
    return {
        "model": model,
        "price_known": known,
        "calls_per_hour": round(calls, 1),
        "usd_per_call": round(per_call + transcribe, 4),
        "usd_per_hour": round(calls * (per_call + transcribe), 3),
    }
