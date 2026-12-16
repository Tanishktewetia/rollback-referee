"""Executor service: the only identity allowed to change Cloud Run traffic.

Locally a poll loop claims ``execute`` and ``reconcile`` jobs. On Cloud Run, Cloud Tasks
calls ``/internal/jobs/{id}/run`` and the work runs inside the request.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from rr_common.internal_auth import InternalCaller
from rr_common.logging import configure_logging
from rr_common.settings import Settings, get_settings
from rr_db.engine import make_engine, make_sessionmaker
from rr_db.runner import Handler, poll_forever, run_one
from rr_domain.ports import Clock, SystemClock
from rr_executor.executor import ExecutorDeps, run_execute, run_reconcile
from rr_executor.run_admin import RunAdminFactory

HANDLERS: dict[str, Handler] = {"execute": run_execute, "reconcile": run_reconcile}


def build_deps(settings: Settings, clock: Clock | None = None) -> ExecutorDeps:
    clock = clock or SystemClock()
    engine = make_engine(
        settings.database_url, settings.db_pool_size, max_overflow=settings.db_max_overflow
    )
    return ExecutorDeps(
        settings=settings,
        sessions=make_sessionmaker(engine),
        clock=clock,
        run_admin=RunAdminFactory(settings, clock),
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging("executor", settings.log_level, json_logs=settings.app_env != "test")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        deps = build_deps(settings)
        app.state.deps = deps
        task = None
        if settings.job_dispatch == "poll":
            task = asyncio.create_task(poll_forever(deps, HANDLERS))
        yield
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="Rollback Referee executor", lifespan=lifespan)
    app.state.settings = settings

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/internal/jobs/{job_id}/run")
    async def run_job(job_id: uuid.UUID, _: InternalCaller) -> dict[str, bool]:
        # A job that is leased, done or not due is acknowledged, not failed: the sweep may
        # queue a second task for a running job, and Cloud Tasks retries any non-2xx.
        return {"ran": await run_one(app.state.deps, HANDLERS, job_id=job_id)}

    return app


def app() -> FastAPI:
    return create_app()
