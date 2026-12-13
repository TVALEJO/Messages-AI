"""Estimación de coste. Precios USD por millón de tokens (input, output).

Valores de las tablas públicas a fecha de escritura; puedes sobrescribirlos con
AI_PRICE_INPUT_PER_MTOK / AI_PRICE_OUTPUT_PER_MTOK en .env.
"""
from __future__ import annotations

from ..config import Settings

PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
    "gpt-4o-mini": (0.15, 0.60),
}

# Supuestos para la estimación previa (por comentario generado)
EST_INPUT_TOKENS = 2200   # system + transcripción + 1 imagen ~768px
EST_OUTPUT_TOKENS = 600   # incluye razonamiento interno (thinking) a esfuerzo bajo


def price_for(s: Settings, model: str) -> tuple[float, float]:
    if s.ai_price_input_per_mtok is not None and s.ai_price_output_per_mtok is not None:
        return s.ai_price_input_per_mtok, s.ai_price_output_per_mtok
    return PRICES.get(model, (5.0, 25.0))  # desconocido => estimación conservadora


def cost_of(s: Settings, model: str, tin: int, tout: int) -> float:
    pin, pout = price_for(s, model)
    return tin / 1e6 * pin + tout / 1e6 * pout


def estimate_hourly(s: Settings, model: str, min_interval: int, max_interval: int, max_per_hour: int) -> dict:
    avg = (max(min_interval, s.min_interval_floor_seconds) + max(max_interval, s.min_interval_floor_seconds)) / 2
    calls = min(3600 / max(avg, 1), max_per_hour * 1.5)  # ~1.5x por los ciclos que acaban en SKIP
    per_call = cost_of(s, model, EST_INPUT_TOKENS, EST_OUTPUT_TOKENS)
    transcribe = 0.0
    if s.transcriber == "openai":
        transcribe = s.capture_seconds / 60 * s.openai_transcribe_price_per_min
    hourly = calls * (per_call + transcribe)
    return {
        "model": model,
        "calls_per_hour": round(calls, 1),
        "usd_per_call": round(per_call + transcribe, 4),
        "usd_per_hour": round(hourly, 3),
    }
