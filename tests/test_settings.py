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
