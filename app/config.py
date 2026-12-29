"""Runtime settings, read from environment variables (12-factor)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TENANT_", extra="ignore")

    database_url: str | None = None          # None: in-memory store (tests, local demo)
    model_provider: str = "offline"          # "offline" or "bedrock"
    bedrock_model_id: str = "anthropic.claude-3-5-haiku-20241022-v1:0"
    aws_region: str = "us-east-1"
    # Local stand-in for the Cognito token signing key. It is a demo value, not a secret.
    token_signing_key: str = "local-demo-signing-key-not-a-secret"
    token_ttl_seconds: int = 3600
    quota_window_seconds: int = 60           # the quota is a per-tenant count in this window
    price_per_1k_tokens_usd: float = 0.002   # synthetic price used for cost tags


@lru_cache
def get_settings() -> Settings:
    return Settings()
