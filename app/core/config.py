from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("DATABASE_URL", "DB_URL"),
    )
    ip_hash_secret: SecretStr | None = None
    env: Literal["development", "test", "production"] = "development"
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-2.5-flash"
    resend_api_key: SecretStr | None = None
    notify_email: str | None = None
    smtp_email: str | None = None
    smtp_password: SecretStr | None = None
    port: int = 8000
    daily_gemini_limit: int = 500
    chat_rate_limit_per_minute: int = 10
    chat_rate_limit_per_hour: int = 60
    session_ttl_seconds: int = 1800
    max_sessions: int = 1000
    max_history_messages: int = 20
    admin_username: str | None = None
    admin_password: SecretStr | None = None
    admin_session_secret: SecretStr | None = None
    public_base_url: str | None = None
    analytics_script_url: str | None = None
    analytics_website_id: str | None = None
    analytics_api_origin: str | None = None

    @field_validator("database_url")
    @classmethod
    def normalize_postgres_url(cls, value: str | None) -> str | None:
        if value and value.startswith("postgres://"):
            return value.replace("postgres://", "postgresql+psycopg://", 1)
        if value and value.startswith("postgresql://"):
            return value.replace("postgresql://", "postgresql+psycopg://", 1)
        return value

    @field_validator("analytics_script_url", "analytics_api_origin")
    @classmethod
    def require_https_analytics_url(cls, value: str | None) -> str | None:
        if value and not value.startswith("https://"):
            raise ValueError("Analytics URLs must use HTTPS")
        return value

    @model_validator(mode="after")
    def require_production_database_and_hash_key(self):
        if self.env == "production":
            missing = []
            if not self.database_url:
                missing.append("DATABASE_URL")
            if not self.ip_hash_secret or not self.ip_hash_secret.get_secret_value():
                missing.append("IP_HASH_SECRET")
            if missing:
                raise ValueError(
                    "Production configuration is missing required settings: " + ", ".join(missing)
                )
        if (
            self.daily_gemini_limit < 1
            or self.chat_rate_limit_per_minute < 1
            or self.chat_rate_limit_per_hour < 1
        ):
            raise ValueError("Rate and daily limits must be positive")
        if self.session_ttl_seconds < 1 or self.max_sessions < 1 or self.max_history_messages < 1:
            raise ValueError("Session limits must be positive")
        if bool(self.analytics_script_url) != bool(self.analytics_website_id):
            raise ValueError("ANALYTICS_SCRIPT_URL and ANALYTICS_WEBSITE_ID must be set together")
        if self.public_base_url and not self.public_base_url.startswith("https://"):
            raise ValueError("PUBLIC_BASE_URL must use HTTPS")
        return self


def get_settings() -> Settings:
    return Settings()
