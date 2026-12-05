"""Application settings, read from environment variables (or a .env file).

Credentials are never hardcoded. API keys are ``SecretStr`` so they don't
appear in logs or error messages by accident.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- database ---
    database_url: str = "postgresql+asyncpg://yubi:yubi@localhost:5432/voice_safety"
    # The API refuses to start without a reachable database when this is true,
    # so audits are never silently left unsaved.
    storage_enabled: bool = True
    db_pool_size: int = Field(default=10, ge=1)
    db_connect_retries: int = Field(default=15, ge=0)

    # --- LLM ---
    # "none" runs deterministic checks only; LLM findings are then reported as
    # unavailable (never as passed).
    llm_provider: Literal["openai", "gemini", "groq", "none"] = "openai"
    # Empty -> provider default (gpt-4o-mini / gemini-2.5-flash).
    llm_model: str | None = None
    openai_api_key: SecretStr | None = None
    google_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    llm_timeout_s: float = Field(default=30.0, gt=0)
    llm_max_retries: int = Field(default=2, ge=0)
    llm_retry_base_delay_s: float = Field(default=1.0, ge=0)
    llm_max_concurrency: int = Field(default=5, ge=1)  # protects provider rate limits
    # LLM findings below this self-reported confidence are discarded as noise.
    llm_min_confidence: float = Field(default=0.5, ge=0, le=1)
    # Mask PII before sending transcripts to a third-party LLM.
    llm_redact_pii: bool = True
    llm_max_transcript_chars: int = Field(default=24_000, ge=1_000)

    # --- speech-to-text ---
    whisper_mode: Literal["api", "local", "disabled"] = "api"
    whisper_model: str = "whisper-1"  # API model; for local mode e.g. "base"
    whisper_timeout_s: float = Field(default=120.0, gt=0)
    whisper_max_retries: int = Field(default=2, ge=0)
    max_audio_mb: float = Field(default=25.0, gt=0)  # OpenAI API upload limit
    max_audio_seconds: float = Field(default=1800.0, gt=0)
    min_audio_seconds: float = Field(default=0.5, ge=0)
    # Formats whose duration can be verified before transcription (via mutagen).
    audio_formats: list[str] = ["wav", "mp3", "m4a", "ogg", "flac"]
    # Segments below this confidence are flagged for the reviewer (never a violation).
    low_confidence_threshold: float = Field(default=0.6, ge=0, le=1)
    audio_storage_dir: Path = PROJECT_ROOT / "data" / "audio_uploads"

    # --- processing ---
    rules_config_path: Path = PROJECT_ROOT / "config" / "rules.yaml"
    max_concurrency: int = Field(default=10, ge=1)

    # --- ingestion limits ---
    max_upload_mb: float = Field(default=10.0, gt=0)  # JSON / CSV uploads
    max_batch_size: int = Field(default=1000, ge=1)  # conversations per request
    max_manual_chars: int = Field(default=100_000, ge=1)

    # --- services ---
    api_base_url: str = "http://localhost:8000"


DEFAULT_LLM_MODELS = {
    "openai": "gpt-4o-mini",
    "gemini": "gemini-2.5-flash",
    "groq": "openai/gpt-oss-120b"
}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
