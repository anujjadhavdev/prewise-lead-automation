"""Application settings loaded from environment variables (fail-fast, no silent fallbacks)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMProvider(StrEnum):
    """Supported structured-LLM backends."""

    OPENROUTER = "openrouter"
    MOCK = "mock"


class Settings(BaseSettings):
    """Strict runtime configuration for API and pipeline workers."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    database_url: str = Field(min_length=1, alias="DATABASE_URL")
    kafka_bootstrap_servers: str = Field(min_length=1, alias="KAFKA_BOOTSTRAP_SERVERS")

    llm_provider: LLMProvider = Field(default=LLMProvider.OPENROUTER, alias="LLM_PROVIDER")
    open_router_api_key: SecretStr = Field(min_length=1, alias="OPEN_ROUTER_API_KEY")
    open_router_base_url: str = Field(
        default="https://openrouter.ai/api/v1",
        min_length=1,
        alias="OPEN_ROUTER_BASE_URL",
    )
    llm_reasoning_model: str = Field(min_length=1, alias="LLM_REASONING_MODEL")
    llm_decision_model: str = Field(
        default="typesafe/jev-latest",
        min_length=1,
        alias="LLM_DECISION_MODEL",
    )
    llm_timeout_seconds: float = Field(default=30.0, gt=0.0, alias="LLM_TIMEOUT_SECONDS")

    verify_webhook_signatures: bool = Field(alias="VERIFY_WEBHOOK_SIGNATURES")
    ig_app_secret: SecretStr | None = Field(default=None, alias="IG_APP_SECRET")
    web_webhook_secret: SecretStr | None = Field(default=None, alias="WEB_WEBHOOK_SECRET")

    max_retries: int = Field(ge=1, le=10, alias="MAX_RETRIES")
    rate_limit_max_messages_per_day: int = Field(ge=1, alias="RATE_LIMIT_MAX_MESSAGES_PER_DAY")
    dedup_window_days: int = Field(ge=1, alias="DEDUP_WINDOW_DAYS")

    emailjs_service_id: str | None = Field(default=None, alias="EMAILJS_SERVICE_ID")
    emailjs_template_id: str | None = Field(default=None, alias="EMAILJS_TEMPLATE_ID")
    emailjs_public_key: str | None = Field(default=None, alias="EMAILJS_PUBLIC_KEY")
    emailjs_private_key: SecretStr | None = Field(default=None, alias="EMAILJS_PRIVATE_KEY")

    langsmith_tracing: bool = Field(default=False, alias="LANGSMITH_TRACING")
    langsmith_api_key: SecretStr | None = Field(default=None, alias="LANGSMITH_API_KEY")
    langsmith_project: str = Field(
        default="prewise-lead-automation",
        min_length=1,
        alias="LANGSMITH_PROJECT",
    )
    langsmith_endpoint: str = Field(
        default="https://api.smith.langchain.com",
        min_length=1,
        alias="LANGSMITH_ENDPOINT",
    )
    langsmith_agent_id: str | None = Field(default=None, alias="LANGSMITH_AGENT_ID")
    langsmith_agent_environment: str | None = Field(
        default=None,
        alias="LANGSMITH_AGENT_ENVIRONMENT",
    )

    @model_validator(mode="after")
    def validate_feature_config(self) -> Settings:
        """Fail fast when a selected integration is missing required credentials."""
        if self.verify_webhook_signatures and (
            self.ig_app_secret is None or self.web_webhook_secret is None
        ):
            raise ValueError(
                "IG_APP_SECRET and WEB_WEBHOOK_SECRET are required when "
                "VERIFY_WEBHOOK_SIGNATURES=true"
            )
        return self


def load_settings() -> Settings:
    """Instantiate and validate Settings from the environment."""
    return Settings()
