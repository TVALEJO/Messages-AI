"""Configuración global leída de .env (nada de secretos hardcodeados)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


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

    # --- IA ---
    ai_provider: Literal["anthropic", "openai"] = "anthropic"
    anthropic_api_key: SecretStr = SecretStr("")
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high"] = "low"
    openai_api_key: SecretStr = SecretStr("")
    openai_vision_model: str = "gpt-4o-mini"
    # Precio por millón de tokens del modelo de visión (para estimar coste).
    # Si los dejas vacíos se usa la tabla interna (ver app/ai/costs.py).
    ai_price_input_per_mtok: float | None = None
    ai_price_output_per_mtok: float | None = None

    # --- Transcripción ---
    transcriber: Literal["local", "openai", "none"] = "local"
    whisper_local_model: str = "small"  # tiny | base | small | medium | large-v3
    whisper_device: str = "auto"  # auto | cpu | cuda
    openai_transcribe_model: str = "whisper-1"
    openai_transcribe_price_per_min: float = 0.006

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

    def missing_required(self) -> list[str]:
        """Devuelve la lista de variables obligatorias que faltan."""
        missing = []
        if not self.kick_client_id:
            missing.append("KICK_CLIENT_ID")
        if not self.kick_client_secret.get_secret_value():
            missing.append("KICK_CLIENT_SECRET")
        if not self.token_encryption_key.get_secret_value():
            missing.append("TOKEN_ENCRYPTION_KEY")
        if self.ai_provider == "anthropic" and not self.anthropic_api_key.get_secret_value():
            missing.append("ANTHROPIC_API_KEY")
        if self.ai_provider == "openai" and not self.openai_api_key.get_secret_value():
            missing.append("OPENAI_API_KEY")
        if self.transcriber == "openai" and not self.openai_api_key.get_secret_value():
            missing.append("OPENAI_API_KEY (TRANSCRIBER=openai)")
        return missing


@lru_cache
def get_settings() -> Settings:
    return Settings()
