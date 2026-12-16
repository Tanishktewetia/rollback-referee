"""Process configuration. Every value comes from the environment (12-factor).

Local development and production differ only in these values; see ``.env.example``.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # An empty value in .env means "not set" (e.g. AZURE_OPENAI_DEPLOYMENT_HARD=).
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_parse_none_str="")

    app_env: Literal["local", "test", "staging", "production"] = "local"
    service_name: str = "rollback-referee"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://referee:referee@localhost:5432/referee"
    # Per process. Worst case per service is instances x (pool + overflow); Terraform
    # checks the sum against the database's connection budget.
    db_pool_size: int = 5
    db_max_overflow: int = 10

    model: Literal["replay", "azure_openai", "gemini"] = "replay"
    # Azure AI Foundry OpenAI deployment, called through the OpenAI SDK's v1 endpoint
    # (https://<resource>.services.ai.azure.com/openai/v1) and the Responses API.
    azure_openai_api_key: SecretStr | None = None
    azure_openai_base_url: str | None = None
    azure_openai_deployment: str = "gpt-5.6-luna"
    # Used only for hard cases (see rr_worker.agent.hardness) and repairs. Empty: luna only.
    azure_openai_deployment_hard: str | None = "gpt-5.6-sol"
    azure_reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] = "low"
    azure_reasoning_effort_hard: Literal["none", "minimal", "low", "medium", "high"] = "medium"
    # Reasoning tokens count toward max_output_tokens in the Responses API.
    azure_max_output_tokens: int = 3000
    azure_max_output_tokens_hard: int = 6000
    # USD per 1M tokens. Luna: $0.20 / $1.20 (Standard Global, short context, after the
    # 2026-07-30 cut; community-reported, check the Azure price sheet). Sol: not
    # published at the time of writing; set it to get accurate costs.
    azure_price_input_per_m: float = 0.20
    azure_price_output_per_m: float = 1.20
    azure_price_input_per_m_hard: float | None = None
    azure_price_output_per_m_hard: float | None = None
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
    prompt_version: str = "investigator_v2"
    prompts_dir: str = "prompts"
    runbooks_dir: str = "runbooks"

    telemetry: Literal["fixture", "gcp", "sim"] = "fixture"
    fixtures_dir: str = "fixtures"
    run_admin: Literal["fake", "gcp", "sim"] = "fake"
    # The simulated Cloud Run region in sim/ (TELEMETRY=sim / RUN_ADMIN=sim); local only.
    sim_url: str = "http://simcloud:8080"
    dashboard_snapshot_cache: bool = False  # direct PostgreSQL primary only
    sim_read_limits: bool = False  # experiment in the production-shaped Docker lab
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
        # Cloud Run always sets K_SERVICE. Local/test there means APP_ENV was lost, and the
        # local defaults are a dev sign-in anyone can use and open internal routes.
        if os.environ.get("K_SERVICE") and self.app_env in ("local", "test"):
            raise ValueError(
                f"APP_ENV={self.app_env} on Cloud Run: set APP_ENV=staging or production"
            )
        if self.app_env in ("staging", "production"):
            if self.auth_mode == "dev":
                raise ValueError("AUTH_MODE=dev is not allowed outside local/test")
            if self.internal_auth == "none":
                raise ValueError("INTERNAL_AUTH=none is not allowed outside local/test")
            if "sim" in (self.telemetry, self.run_admin):
                raise ValueError("TELEMETRY/RUN_ADMIN=sim is not allowed outside local/test")
            if self.run_admin != "gcp" or self.telemetry != "gcp":
                raise ValueError("Hosted services require RUN_ADMIN=gcp and TELEMETRY=gcp")
            # Anyone can mint a Google-signed ID token, so the audience and the caller
            # list are what keep the internal routes internal.
            if not self.oidc_audience or not self.oidc_allowed_emails:
                raise ValueError("Hosted services need OIDC_AUDIENCE and OIDC_ALLOWED_EMAILS")
            # Poll mode runs no background loop on Cloud Run; jobs would never run.
            dispatch = (
                self.cloud_tasks_queue,
                self.worker_url,
                self.executor_url,
                self.tasks_service_account,
            )
            if self.job_dispatch != "cloud_tasks" or not all(dispatch):
                raise ValueError(
                    "Hosted services need JOB_DISPATCH=cloud_tasks with CLOUD_TASKS_QUEUE, "
                    "WORKER_URL, EXECUTOR_URL and TASKS_SERVICE_ACCOUNT"
                )
            # An investigation can make two model calls (a run and one repair) plus its
            # telemetry reads; an execution waits up to 120 s on the operation. A lease
            # shorter than that lets the sweep hand a healthy job to a second instance.
            needed = int(2 * self.model_timeout_s + 60)
            if self.job_lease_s < needed:
                raise ValueError(
                    f"Hosted services need JOB_LEASE_S of at least {needed} s "
                    "(two model budgets plus a minute)"
                )
        if self.auth_mode == "supabase" and not self.supabase_jwks_url:
            raise ValueError("AUTH_MODE=supabase needs SUPABASE_JWKS_URL")
        if _port(self.database_url) == 6543:
            # Supabase's transaction pooler (Supavisor, like PgBouncer in transaction mode)
            # can run each statement on a different server connection, which breaks
            # asyncpg's prepared statements at random.
            raise ValueError(
                "DATABASE_URL uses the transaction pooler (port 6543); use the session "
                "pooler (port 5432 on the same host) or a direct connection"
            )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def _port(url: str) -> int | None:
    try:
        return urlsplit(url).port
    except ValueError:  # not a URL this check can read; the driver will say why
        return None
