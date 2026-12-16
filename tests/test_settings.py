"""Settings refuse local-only modes in staging and production."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from rr_common.settings import Settings

HOSTED: dict[str, Any] = {
    "app_env": "staging",
    "auth_mode": "supabase",
    "supabase_jwks_url": "https://example.supabase.co/auth/v1/.well-known/jwks.json",
    "internal_auth": "oidc",
    "telemetry": "gcp",
    "run_admin": "gcp",
    "oidc_audience": "https://rr-api-123.a.run.app",
    "oidc_allowed_emails": ["sa-invoker@rr-staging.iam.gserviceaccount.com"],
    "job_dispatch": "cloud_tasks",
    "cloud_tasks_queue": "projects/rr-staging/locations/us-central1/queues/rr-jobs",
    "worker_url": "https://rr-worker-123.a.run.app",
    "executor_url": "https://rr-executor-123.a.run.app",
    "tasks_service_account": "sa-invoker@rr-staging.iam.gserviceaccount.com",
    "job_lease_s": 300,
}


def _settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **{**HOSTED, **overrides})


def test_a_hosted_configuration_is_accepted() -> None:
    assert _settings().app_env == "staging"


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"auth_mode": "dev"}, "AUTH_MODE=dev is not allowed"),
        ({"internal_auth": "none"}, "INTERNAL_AUTH=none is not allowed"),
        ({"telemetry": "sim"}, "TELEMETRY/RUN_ADMIN=sim is not allowed"),
        ({"run_admin": "sim"}, "TELEMETRY/RUN_ADMIN=sim is not allowed"),
        ({"app_env": "production", "telemetry": "sim"}, "TELEMETRY/RUN_ADMIN=sim is not allowed"),
    ],
)
def test_local_only_modes_are_refused_when_hosted(override: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _settings(**override)


def test_the_simulation_lab_runs_locally() -> None:
    s = _settings(app_env="local", auth_mode="dev", internal_auth="none", telemetry="sim")
    assert s.telemetry == "sim" and s.sim_url == "http://simcloud:8080"


@pytest.mark.parametrize("env", ["staging", "production"])
@pytest.mark.parametrize("override", [{"run_admin": "fake"}, {"telemetry": "fixture"}])
def test_hosted_services_require_real_adapters(env: str, override: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="gcp"):
        _settings(app_env=env, **override)


def test_every_service_sizes_its_pool_from_settings() -> None:
    """Terraform sets DB_POOL_SIZE and DB_MAX_OVERFLOW per service to fit the database's
    connection budget, so every process must actually use them."""
    from rr_executor.main import build_deps as executor_deps
    from rr_worker.main import build_deps as worker_deps

    s = Settings(_env_file=None, app_env="test", db_pool_size=2, db_max_overflow=1)
    for deps in (worker_deps(s), executor_deps(s)):
        pool = deps.sessions.kw["bind"].pool
        assert (pool.size(), pool._max_overflow) == (2, 1)  # type: ignore[attr-defined]


async def test_api_sizes_its_pool_from_settings() -> None:
    from rr_api.main import create_app

    app = create_app(Settings(_env_file=None, app_env="test", db_pool_size=2, db_max_overflow=1))
    async with app.router.lifespan_context(app):
        pool = app.state.engine.pool
        assert (pool.size(), pool._max_overflow) == (2, 1)


def test_the_full_hosted_configuration_is_accepted() -> None:
    assert _settings().job_dispatch == "cloud_tasks"


@pytest.mark.parametrize("override", [{"oidc_audience": None}, {"oidc_allowed_emails": []}])
def test_hosted_internal_auth_pins_audience_and_callers(override: dict[str, Any]) -> None:
    """Without both, any Google-signed ID token, which anyone can mint, reaches the
    internal routes."""
    with pytest.raises(ValidationError, match="OIDC"):
        _settings(**override)


@pytest.mark.parametrize(
    "override",
    [
        {"job_dispatch": "poll"},
        {"cloud_tasks_queue": None},
        {"worker_url": None},
        {"executor_url": None},
        {"tasks_service_account": None},
    ],
)
def test_hosted_dispatch_is_fully_configured_cloud_tasks(override: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="JOB_DISPATCH"):
        _settings(**override)


def test_hosted_worker_refuses_the_replayed_model() -> None:
    from rr_worker.main import build_deps

    with pytest.raises(ValueError, match="MODEL=replay"):
        build_deps(_settings(model="replay"))


@pytest.mark.parametrize(("lease", "model_timeout"), [(120, 120.0), (299, 120.0), (300, 150.0)])
def test_hosted_job_lease_outlasts_the_slowest_investigation(
    lease: int, model_timeout: float
) -> None:
    """EC-JOB-010/015, EC-EXE-007: a lease shorter than the handler lets the sweep hand a
    healthy job to a second instance: a second paid model run, or an execution whose
    outcome the first instance can no longer record."""
    with pytest.raises(ValueError, match="JOB_LEASE_S"):
        _settings(job_lease_s=lease, model_timeout_s=model_timeout)


def test_local_lease_stays_short_for_fast_recovery() -> None:
    assert Settings(_env_file=None).job_lease_s == 120


@pytest.mark.parametrize("app_env", ["local", "test"])
def test_local_defaults_are_refused_on_cloud_run(
    monkeypatch: pytest.MonkeyPatch, app_env: str
) -> None:
    """EC-API-019: a hosted deploy that loses APP_ENV falls back to the local defaults:
    a dev sign-in anyone can mint, a public dev secret and unauthenticated internal
    routes. Cloud Run always sets K_SERVICE, so that combination is refused."""
    monkeypatch.setenv("K_SERVICE", "rr-api")
    with pytest.raises(ValueError, match="Cloud Run"):
        Settings(_env_file=None, app_env=app_env)


def test_hosted_settings_still_start_on_cloud_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_SERVICE", "rr-api")
    assert _settings().app_env == "staging"


def test_the_transaction_pooler_is_refused() -> None:
    # EC-OPS-012: Supavisor/PgBouncer in transaction mode hand each statement to any server
    # connection, which breaks asyncpg's prepared statements at random.
    url = "postgresql+asyncpg://rr.ref:pw@aws-0-us-east-1.pooler.supabase.com:6543/postgres"
    with pytest.raises(ValueError, match="session pooler"):
        _settings(database_url=url)


def test_the_session_pooler_is_accepted() -> None:
    url = "postgresql+asyncpg://rr.ref:pw@aws-0-us-east-1.pooler.supabase.com:5432/postgres"
    assert _settings(database_url=url).database_url == url
