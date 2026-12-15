"""Process configuration. Every value comes from the environment (12-factor).

Local development and production differ only in these values; see ``.env.example``.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["local", "test", "staging", "production"] = "local"
    service_name: str = "rollback-referee"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://referee:referee@localhost:5432/referee"
    db_pool_size: int = 5

    model: Literal["replay", "gemini"] = "replay"
    gemini_model_id: str = "gemini-3.8-flash"
    gemini_api_key: SecretStr | None = None
    google_genai_use_vertexai: bool = False
    google_cloud_project: str | None = None
    google_cloud_location: str = "us-central1"
    # USD per 1M tokens for the pinned model (thinking tokens bill as output). Published
    # gemini-3.8-flash rate: $0.75 / $3.75 until 2026-12-31, $1.50 / $7.50 from
    # 2027-01-01. Update these with the pin; every investigation stores its cost.
    gemini_price_input_per_m: float = 0.75
    gemini_price_output_per_m: float = 3.75
    gemini_thinking_level: Literal["minimal", "low", "medium", "high"] = "low"
    # The plan's budget was 60 s; measured Gemini API latency under load swings from 3 s
    # to 95 s per call, so each call is capped and retried inside a total budget.
    model_timeout_s: float = 120.0
    model_call_timeout_s: float = 40.0
    prompt_version: str = "investigator_v1"
    prompts_dir: str = "prompts"
    runbooks_dir: str = "runbooks"

    telemetry: Literal["fixture", "gcp"] = "fixture"
    fixtures_dir: str = "fixtures"
    run_admin: Literal["fake", "gcp"] = "fake"
    fake_run_admin_state: str | None = None  # JSON file so the fake survives restarts

    job_dispatch: Literal["poll", "cloud_tasks"] = "poll"
    poll_interval_s: float = 1.0
    job_lease_s: int = 120
    cloud_tasks_queue: str | None = None  # projects/<p>/locations/<l>/queues/<q>
    worker_url: str | None = None
    executor_url: str | None = None
    tasks_service_account: str | None = None

    auth_mode: Literal["dev", "supabase"] = "dev"
    dev_jwt_secret: SecretStr = SecretStr("change-me-local-only")
    supabase_jwks_url: str | None = None
    supabase_audience: str = "authenticated"

    internal_auth: Literal["none", "oidc"] = "none"
    oidc_audience: str | None = None
    oidc_allowed_emails: list[str] = Field(default_factory=list)

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    policy_version: str = "v1"
    recovery_policy_version: str = "v1"

    @model_validator(mode="after")
    def _production_guards(self) -> Settings:
        if self.app_env in ("staging", "production"):
            if self.auth_mode == "dev":
                raise ValueError("AUTH_MODE=dev is not allowed outside local/test")
            if self.internal_auth == "none":
                raise ValueError("INTERNAL_AUTH=none is not allowed outside local/test")
        if self.auth_mode == "supabase" and not self.supabase_jwks_url:
            raise ValueError("AUTH_MODE=supabase needs SUPABASE_JWKS_URL")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
