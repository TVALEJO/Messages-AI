"""Modelos de datos (validación con Pydantic)."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

SLUG_RE = re.compile(r"^[A-Za-z0-9_\-]{1,25}$")  # la API admite slugs de hasta 25 caracteres

_KICK_URL_RE = re.compile(r"^(https?://)?(www\.)?kick\.com/")


class SessionConfig(BaseModel):
    """Configuración editable de una sesión (una por cuenta)."""

    channel_slug: str = ""
    min_interval_s: int = Field(default=120, ge=10, le=3600)
    max_interval_s: int = Field(default=300, ge=10, le=7200)
    max_chars: int = Field(default=60, ge=10, le=500)
    personality: str = Field(
        default=("Fan latinoamericano, colombiano, muy relajado y buena onda. Escribe cortico, casi todo en "
                 "minúsculas y sin punto final. Usa de vez en cuando, sin exagerar, expresiones como parce, uy, "
                 "severo, bacano, qué nota, de una."),
        max_length=1000,
    )
    language: str = Field(default="español", max_length=40)
    game: str = Field(default="", max_length=80)
    max_per_hour: int = Field(default=12, ge=1, le=120)
    daily_budget_usd: float = Field(default=1.0, ge=0, le=100)
    require_approval: bool = False  # True = modo revisión: tú apruebas cada mensaje
    skip_if_not_live: bool = True
    read_chat: bool = True         # solo en la web: tener en cuenta lo que escribe la gente en el chat
    # Horario: fuera de él no comenta ni gasta. Si termina antes de empezar, cruza la medianoche
    schedule_on: bool = False
    schedule_days: str = Field(default="0123456", pattern=r"^[0-6]{0,7}$")   # 0 = lunes
    schedule_start: str = Field(default="18:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    schedule_end: str = Field(default="23:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    timezone: str = Field(default="", max_length=60)   # zona del navegador (America/Bogota); vacía = la del equipo

    @field_validator("channel_slug")
    @classmethod
    def _slug(cls, v: str) -> str:
        # Vale el nombre, @nombre o la URL del canal (con o sin https, www, /videos, ?parámetros...)
        v = _KICK_URL_RE.sub("", v.strip().lower()).lstrip("@")
        v = re.split(r"[/?#]", v, maxsplit=1)[0]
        if v and not SLUG_RE.match(v):
            raise ValueError("Canal no válido: pega la URL del canal o su nombre (letras, números, _ y -, máx. 25)")
        return v

    @model_validator(mode="after")
    def _intervals(self) -> "SessionConfig":
        if self.max_interval_s < self.min_interval_s:
            raise ValueError("El intervalo máximo debe ser >= al mínimo")
        if self.schedule_on and not self.schedule_days:
            raise ValueError("Elige al menos un día en el horario")
        return self


class Account(BaseModel):
    id: int
    kick_user_id: int
    username: str
    label: str = ""


SessionState = Literal["stopped", "starting", "running", "paused", "error"]


class PendingMessage(BaseModel):
    id: str
    text: str
    created_at: float
    frame_b64: str | None = None
    transcript: str = ""
