"""Configuración global leída de .env (nada de secretos hardcodeados)."""
from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .ai.presets import PRESETS, Preset

FROZEN = bool(getattr(sys, "frozen", False))  # True dentro del .exe (PyInstaller)
# Carpeta de trabajo: junto al .exe (ahí van .env y data/) o la raíz del proyecto.
BASE_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent
# Recursos empaquetados (static/, .env.example): dentro del .exe o la raíz del proyecto.
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))

AIProvider = Literal[
    "anthropic", "openai", "gemini", "groq", "openrouter", "mistral", "deepseek",
    "xai", "together", "ollama", "lmstudio", "custom",
]
TranscriberName = Literal["local", "openai", "groq", "together", "ollama", "custom", "none"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- Servidor local ---
    host: str = "127.0.0.1"
    port: int = 8421

    # --- Kick (app creada en https://kick.com/settings/developer) ---
    kick_client_id: str = ""
    kick_client_secret: SecretStr = SecretStr("")
    kick_redirect_uri: str = "http://localhost:8421/callback"
    kick_oauth_base: str = "https://id.kick.com"
    kick_api_base: str = "https://api.kick.com"
    kick_scopes: str = "user:read channel:read chat:write"

    # --- Cifrado de tokens (Fernet). Genera con: python -m scripts.gen_key ---
    token_encryption_key: SecretStr = SecretStr("")

    # --- IA (genérico: vale para cualquier proveedor) ---
    ai_provider: AIProvider = "anthropic"
    ai_api_key: SecretStr = SecretStr("")
    ai_model: str = ""
    ai_base_url: str = ""                       # obligatorio con AI_PROVIDER=custom
    ai_vision: Literal["auto", "true", "false"] = "auto"
    ai_max_output_tokens: int = Field(default=300, ge=50, le=4000)  # proveedores compatibles con OpenAI
    # Precio por millón de tokens si tu modelo no está en la tabla interna (app/ai/costs.py)
    ai_price_input_per_mtok: float | None = None
    ai_price_output_per_mtok: float | None = None

    # --- Compatibilidad con la configuración anterior (siguen funcionando) ---
    anthropic_api_key: SecretStr = SecretStr("")
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high"] = "low"
    openai_api_key: SecretStr = SecretStr("")
    openai_vision_model: str = "gpt-4o-mini"

    # --- Transcripción ---
    transcriber: TranscriberName = "local"
    whisper_local_model: str = "small"  # tiny | base | small | medium | large-v3
    whisper_device: str = "auto"  # auto | cpu | cuda
    transcribe_api_key: SecretStr = SecretStr("")
    transcribe_model: str = Field(default="", validation_alias=AliasChoices(
        "transcribe_model", "TRANSCRIBE_MODEL", "openai_transcribe_model", "OPENAI_TRANSCRIBE_MODEL"))
    transcribe_base_url: str = ""
    transcribe_price_per_min: float | None = Field(default=None, validation_alias=AliasChoices(
        "transcribe_price_per_min", "TRANSCRIBE_PRICE_PER_MIN",
        "openai_transcribe_price_per_min", "OPENAI_TRANSCRIBE_PRICE_PER_MIN"))

    # --- Captura ---
    ffmpeg_path: str = "ffmpeg"
    streamlink_path: str = "streamlink"
    ytdlp_path: str = "yt-dlp"
    capture_seconds: int = Field(default=20, ge=5, le=60)
    stream_quality: str = "480p,360p,worst"

    # --- Límites de seguridad globales (suelos que la UI no puede saltarse) ---
    min_interval_floor_seconds: int = Field(default=30, ge=10)
    max_messages_per_hour_cap: int = Field(default=30, ge=1)
    global_daily_budget_usd: float = Field(default=5.0, ge=0)
    allow_multiple_accounts_same_channel: bool = False

    # --- Aviso de actualizaciones (GitHub Releases, máx. 1 consulta al día; solo avisa) ---
    update_check: bool = True
    update_repo: str = "TVALEJO/messages-ai"

    # --- Rutas ---
    data_dir: Path = BASE_DIR / "data"
    log_level: str = "INFO"

    @field_validator("data_dir")
    @classmethod
    def _mkdir(cls, v: Path) -> Path:
        v.mkdir(parents=True, exist_ok=True)
        (v / "tmp").mkdir(exist_ok=True)
        return v

    @property
    def db_path(self) -> Path:
        return self.data_dir / "kickcomment.db"

    # ------------------------------------------------------------------ IA resuelta
    @property
    def preset(self) -> Preset | None:
        return PRESETS.get(self.ai_provider)

    def resolved_ai_key(self) -> str:
        key = self.ai_api_key.get_secret_value()
        if not key and self.ai_provider == "anthropic":
            key = self.anthropic_api_key.get_secret_value()
        if not key and self.ai_provider == "openai":
            key = self.openai_api_key.get_secret_value()
        if not key and self.preset:
            key = self.preset.default_key
        return key

    def resolved_ai_model(self) -> str:
        if self.ai_model:
            return self.ai_model
        if self.ai_provider == "anthropic":
            return self.anthropic_model
        if self.ai_provider == "openai":
            return self.openai_vision_model
        return ""

    def resolved_ai_base_url(self) -> str | None:
        if self.ai_base_url:
            return self.ai_base_url
        return self.preset.base_url if self.preset else None

    def resolved_ai_vision(self) -> bool:
        if self.ai_vision != "auto":
            return self.ai_vision == "true"
        return self.preset.vision if self.preset else True

    # ------------------------------------------------------------------ transcripción resuelta
    @property
    def transcribe_preset(self) -> Preset | None:
        return PRESETS.get(self.transcriber)

    def resolved_transcribe_key(self) -> str:
        key = self.transcribe_api_key.get_secret_value()
        if not key and self.transcriber == self.ai_provider:
            key = self.ai_api_key.get_secret_value()
        if not key and self.transcriber == "openai":
            key = self.openai_api_key.get_secret_value()
        if not key and self.transcribe_preset:
            key = self.transcribe_preset.default_key
        return key

    def resolved_transcribe_model(self) -> str:
        if self.transcribe_model:
            return self.transcribe_model
        return self.transcribe_preset.default_transcribe_model if self.transcribe_preset else ""

    def resolved_transcribe_base_url(self) -> str | None:
        if self.transcribe_base_url:
            return self.transcribe_base_url
        return self.transcribe_preset.base_url if self.transcribe_preset else None

    def resolved_transcribe_price(self) -> float:
        if self.transcribe_price_per_min is not None:
            return self.transcribe_price_per_min
        return 0.006 if self.transcriber == "openai" else 0.0

    # ------------------------------------------------------------------ validación
    def missing_required(self) -> list[str]:
        """Devuelve la lista de variables obligatorias que faltan o son incoherentes."""
        missing = []
        if not self.kick_client_id:
            missing.append("KICK_CLIENT_ID")
        if not self.kick_client_secret.get_secret_value():
            missing.append("KICK_CLIENT_SECRET")
        if not self.token_encryption_key.get_secret_value():
            missing.append("TOKEN_ENCRYPTION_KEY")
        if not self.resolved_ai_key():
            missing.append(f"AI_API_KEY (proveedor {self.ai_provider})")
        if not self.resolved_ai_model():
            missing.append(f"AI_MODEL (elige un modelo de {self.ai_provider})")
        if self.ai_provider == "custom" and not self.ai_base_url:
            missing.append("AI_BASE_URL (obligatorio con AI_PROVIDER=custom)")
        if self.transcriber not in ("local", "none"):
            if not self.resolved_transcribe_key():
                missing.append(f"TRANSCRIBE_API_KEY (TRANSCRIBER={self.transcriber})")
            if not self.resolved_transcribe_model():
                missing.append(f"TRANSCRIBE_MODEL (TRANSCRIBER={self.transcriber})")
            if self.transcriber == "custom" and not self.transcribe_base_url:
                missing.append("TRANSCRIBE_BASE_URL (obligatorio con TRANSCRIBER=custom)")
        return missing


@lru_cache
def get_settings() -> Settings:
    return Settings()
