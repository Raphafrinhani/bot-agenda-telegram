"""Configuração local; nenhuma integração é iniciada neste módulo."""

from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="forbid",
        hide_input_in_errors=True,
    )

    telegram_bot_token: SecretStr | None = Field(default=None, repr=False)
    telegram_user_id: int | None = Field(default=None, gt=0, repr=False)
    timezone: str = "America/Sao_Paulo"
    default_duration_minutes: int = Field(default=60, gt=0)
    google_calendar_id: str | None = Field(default=None, repr=False)
    google_credentials_path: Path = Path("private/credentials.json")
    google_token_path: Path = Path("private/token.json")
    database_path: Path = Path("data/agenda.sqlite3")
    ai_provider: Literal["disabled", "ollama"] = "disabled"
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:4b"

    @field_validator("telegram_bot_token", "telegram_user_id", "google_calendar_id", mode="before")
    @classmethod
    def empty_as_none(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Informe um fuso IANA válido") from exc
        return value
