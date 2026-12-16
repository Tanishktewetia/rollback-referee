"""Worker service: investigation and verification jobs.

Locally (``JOB_DISPATCH=poll``) a background loop claims jobs from Postgres. On Cloud
Run (``JOB_DISPATCH=cloud_tasks``) Cloud Tasks calls ``/internal/jobs/{id}/run`` once per
job; Cloud Run throttles CPU after a response, so the work happens inside the request.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI

from rr_common.internal_auth import InternalCaller
from rr_common.logging import configure_logging
from rr_common.settings import Settings, get_settings
from rr_db import jobs
from rr_db.actions import expire_action
from rr_db.engine import make_engine, make_sessionmaker, transaction
from rr_db.models import Incident
from rr_db.runner import Handler, poll_forever, run_one
from rr_domain.ports import Clock, SystemClock, TelemetryPort
from rr_telemetry.factory import telemetry_for
from rr_worker.agent.adapters import Pricing, build_model
from rr_worker.investigation import WorkerDeps, run_investigation
from rr_worker.runbooks import FileRunbooks
from rr_worker.verification import run_verification


async def run_expire(deps: WorkerDeps, job: jobs.ClaimedJob) -> None:
    """A proposal nobody decided on within its window expires and the incident escalates."""
    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        now = deps.clock.now()
        await expire_action(s, uuid.UUID(job.payload["action_id"]), now)
        await jobs.complete(s, job, now)


HANDLERS: dict[str, Handler] = {
    "investigate": run_investigation,
    "verify": run_verification,
    "expire_action": run_expire,
}


def build_deps(settings: Settings, clock: Clock | None = None) -> WorkerDeps:
    engine = make_engine(
        settings.database_url, settings.db_pool_size, max_overflow=settings.db_max_overflow
    )

    def telemetry(incident: Incident, applied_at: datetime | None = None) -> TelemetryPort:
        return telemetry_for(
            settings.telemetry,
            fixtures_dir=settings.fixtures_dir,
            fixture=incident.telemetry_source,
            t0=incident.opened_at,
            applied_at=applied_at,
            sim_url=settings.sim_url,
        )

    return WorkerDeps(
        settings=settings,
        sessions=make_sessionmaker(engine),
        clock=clock or SystemClock(),
        telemetry=telemetry,
        runbooks=FileRunbooks(settings.runbooks_dir),
        model=build_model(
            settings,
            Pricing(settings.gemini_price_input_per_m, settings.gemini_price_output_per_m),
        ),
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging("worker", settings.log_level, json_logs=settings.app_env != "test")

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

    app = FastAPI(title="Rollback Referee worker", lifespan=lifespan)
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
