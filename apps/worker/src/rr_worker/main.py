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

from fastapi import FastAPI, HTTPException, status

from rr_common.internal_auth import InternalCaller
from rr_common.logging import configure_logging
from rr_common.settings import Settings, get_settings
from rr_db.engine import make_engine, make_sessionmaker
from rr_db.models import Incident
from rr_domain.ports import Clock, SystemClock, TelemetryPort
from rr_telemetry.factory import telemetry_for
from rr_worker.agent.adapters import Pricing, build_model
from rr_worker.investigation import WorkerDeps, run_investigation
from rr_worker.runbooks import FileRunbooks
from rr_worker.runner import Handler, poll_forever, run_one

HANDLERS: dict[str, Handler] = {"investigate": run_investigation}


def build_deps(settings: Settings, clock: Clock | None = None) -> WorkerDeps:
    engine = make_engine(settings.database_url, settings.db_pool_size)

    def telemetry(incident: Incident, applied_at: datetime | None = None) -> TelemetryPort:
        return telemetry_for(
            settings.telemetry,
            fixtures_dir=settings.fixtures_dir,
            fixture=incident.telemetry_source,
            t0=incident.opened_at,
            applied_at=applied_at,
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

    @app.post("/internal/jobs/{job_id}/run", status_code=status.HTTP_204_NO_CONTENT)
    async def run_job(job_id: uuid.UUID, _: InternalCaller) -> None:
        if not await run_one(app.state.deps, HANDLERS, job_id=job_id):
            raise HTTPException(status.HTTP_409_CONFLICT, "job is leased, done or not due")

    return app


def app() -> FastAPI:
    return create_app()
