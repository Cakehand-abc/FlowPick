from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    APP_NAME: str = "FlowPick API"
    APP_ENV: str = "development"
    DEBUG: bool = True
    API_V1_PREFIX: str = "/api/v1"

    DATABASE_URL: str = (
        "postgresql+asyncpg://flowpick:flowpick_dev_pass@127.0.0.1:5433/flowpick"
    )

    JWT_SECRET_KEY: str = "dev-insecure-secret-key-change-me"
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 10080

    OWNER_USERNAME: str = "owner"
    OWNER_PASSWORD: str = "change-me-123456"
    OWNER_REAL_NAME: str = ""

    CORS_ORIGINS: str = "*"

    # Phase 4A: Optional IMAP bank email auto-ingestion
    IMAP_ENABLED: bool = False
    IMAP_HOST: str = ""
    IMAP_PORT: int = 993
    IMAP_USERNAME: str = ""
    IMAP_PASSWORD: str = ""
    IMAP_SENDER_ALLOWLIST: str = ""
    IMAP_POLL_INTERVAL_SECONDS: int = 120
    IMAP_CURRENT_MONTH_ONLY: bool = True

    # Optional OpenAI-compatible LLM fallback for email parsing
    LLM_API_BASE_URL: str = ""
    LLM_API_KEY: str = ""
    LLM_MODEL: str = ""
    VLM_API_BASE_URL: str = ""
    VLM_API_KEY: str = ""
    VLM_MODEL: str = ""
    ASR_MODEL: str = "qwen3.5-omni-flash"
    CLASSIFIER_MODE: Literal["rules_first", "llm_first"] = "rules_first"
    LLM_CLASSIFY_TIMEOUT_SECONDS: float = 10.0
    LLM_ENABLE_THINKING: bool = False
    AUTO_CONFIRM_PENDING_ENABLED: bool = False
    AUTO_CONFIRM_MIN_CONFIDENCE: int = 7500
    WEB_DIST_DIR: str = "/opt/flowpick/web"

    # Phase 5B: Investment NAV sync & DCA prebooking cron
    INVEST_CRON_ENABLED: bool = False
    INVEST_NAV_SYNC_HOUR: int = 22
    INVEST_DCA_BOOK_HOUR: int = 8
    INVEST_DCA_BOOK_MINUTE: int = 0
    INVEST_NAV_TIMEOUT_SECONDS: float = 10.0

    # Diagnostics & persistent logs
    LOG_DIR: str = "logs"
    LOG_RETENTION_DAYS: int = 30
    LOG_LEVEL: str = "INFO"

    @property
    def cors_origin_list(self) -> list[str]:
        if self.CORS_ORIGINS.strip() == "*":
            return ["*"]
        return [item.strip() for item in self.CORS_ORIGINS.split(",") if item.strip()]

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        if self.APP_ENV not in {"development", "test"}:
            if self.JWT_SECRET_KEY in {
                "dev-insecure-secret-key-change-me",
                "change-this-to-a-long-random-secret",
            }:
                raise ValueError("JWT_SECRET_KEY must be customized outside development")
            if self.OWNER_PASSWORD == "change-me-123456":
                raise ValueError("OWNER_PASSWORD must be customized outside development")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
