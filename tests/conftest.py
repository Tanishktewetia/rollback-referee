"""Shared pytest fixtures.

Integration tests get a throwaway Postgres 16 from Testcontainers, migrated with the
real Alembic migrations, and every test starts from empty tables.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from rr_db.engine import make_engine, make_sessionmaker
from rr_domain.ports import FakeClock
from rr_executor.executor import ExecutorDeps
from rr_executor.run_admin import RunAdminFactory
from rr_worker.investigation import WorkerDeps
from tests.flows import make_deps

ROOT = Path(__file__).resolve().parent.parent

TABLES = [
    "audit_events",
    "decisions",
    "verification_runs",
    "actions",
    "evidence",
    "investigations",
    "alert_events",
    "incidents",
    "jobs",
    "operators",
    "services",
]


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """A migrated Postgres. Uses TEST_DATABASE_URL if set, else a Testcontainer."""
    if url := os.environ.get("TEST_DATABASE_URL"):
        _migrate(url)
        yield url
        return
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as pg:
        url = pg.get_connection_url()
        _migrate(url)
        yield url


def _migrate(url: str) -> None:
    env = {**os.environ, "DATABASE_URL": url}
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
    )


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    eng = make_engine(database_url)
    async with eng.begin() as conn:
        await conn.execute(text(f"TRUNCATE {', '.join(TABLES)} CASCADE"))
    yield eng
    await eng.dispose()


@pytest.fixture
def sessions(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_sessionmaker(engine)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(datetime(2026, 12, 1, 12, 0, tzinfo=UTC))


@pytest.fixture
async def deps(
    database_url: str, sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> WorkerDeps:
    return await make_deps(database_url, sessions, clock)


@pytest.fixture
def executor(deps: WorkerDeps) -> ExecutorDeps:
    return ExecutorDeps(
        settings=deps.settings,
        sessions=deps.sessions,
        clock=deps.clock,
        run_admin=RunAdminFactory(deps.settings, deps.clock),
    )
