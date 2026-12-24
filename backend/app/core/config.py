import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_dataset_path() -> str:
    return str(Path(__file__).resolve().parents[4] / "delivery_pack_v1" / "ndr_events.jsonl")


def _resolve_default_env_file() -> Path:
    repo_root_env = Path(__file__).resolve().parents[3] / ".env"
    if repo_root_env.exists():
        return repo_root_env
    return Path(".env")


class Settings(BaseSettings):
    """Centralized application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=_resolve_default_env_file(),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Dellivery NDR Rescue"
    app_env: str = "development"
    log_level: str = "INFO"
    default_timezone: str = "Asia/Kolkata"

    # Primary Database (PostgreSQL) & Redis
    database_url: str = "postgresql+psycopg://aryan@localhost:5432/dellivery_ndr"
    test_database_url: str = "postgresql+psycopg://aryan@localhost:5432/dellivery_ndr_test"
    redis_url: str = "redis://localhost:6379/0"

    # TMS Integration
    tms_mode: Literal["mock", "real"] = "mock"
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = Field(default="sandbox-dev-key-local", repr=False)
    tms_rate_limit_per_min: int = 30
    tms_max_retries: int = 3
    tms_base_backoff_seconds: float = 0.2
    ndr_dataset_path: str = Field(default_factory=_default_dataset_path)

    @field_validator("ndr_dataset_path", mode="before")
    @classmethod
    def _empty_dataset_uses_default(cls, value: str | None) -> str:
        if not value or not str(value).strip():
            return _default_dataset_path()
        return str(value)

    # LLM Integration
    llm_mode: Literal["mock", "gemini", "openai"] = "mock"
    gemini_api_key: str = Field(default="", repr=False)
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_batch_size: int = 20
    gemini_rate_limit_wait_seconds: float = 62.0
    gemini_rate_limit_max_retries: int = 3
    openai_api_key: str = Field(default="", repr=False)
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    llm_fallback_enabled: bool = True
    llm_fallback_chain: str = ""
    llm_circuit_failure_threshold: int = 3
    llm_circuit_recovery_seconds: float = 60.0

    # Outbound WhatsApp Messaging & Durable Outreach Worker
    messaging_mode: Literal["db_only", "mock"] = "db_only"
    outreach_batch_size: int = 20
    outreach_max_attempts: int = 3
    outreach_base_backoff_seconds: float = 1.0
    outreach_lease_seconds: int = 120
    outreach_rate_limit_per_min: int = 30
    auto_enqueue_outreach_on_poll: bool = True

    # Evaluation API Gate (disabled by default outside eval environments)
    enable_eval_api: bool = False

    # Operations Console Auth & CORS
    ops_auth_secret: str = Field(default="change-this-ops-secret", repr=False)
    ops_api_token: str = Field(default="dev-ops-token-change-me", repr=False)
    enable_reviewer_demo: bool = False
    ops_reviewer_token: str = Field(default="", repr=False)
    reviewer_operator_id: str = "reviewer.ops"
    cron_secret: str = Field(default="", repr=False)
    tms_webhook_secret: str = Field(default="", repr=False)
    cors_origins: str = ""

    @model_validator(mode="after")
    def _resolve_cloud_database_url(self) -> "Settings":
        # Prefer Vercel/Neon POSTGRES_URL when DATABASE_URL is still the local dev default
        raw = self.database_url
        if "localhost" in raw and not os.environ.get("DATABASE_URL"):
            raw = (
                os.environ.get("POSTGRES_URL")
                or os.environ.get("POSTGRES_PRISMA_URL")
                or raw
            )
        if raw.startswith("postgres://"):
            raw = "postgresql+psycopg://" + raw[len("postgres://") :]
        elif raw.startswith("postgresql://"):
            raw = "postgresql+psycopg://" + raw[len("postgresql://") :]
        self.database_url = raw
        return self

    # Business Metrics & SLA Thresholds
    cost_alert_threshold_inr: float = 10.0
    sla_contact_minutes: int = 30
    bill_db_only_messaging: bool = False
    reminder_skip_db_only: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
