"""FastAPI app factory."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from rr_api.routes import actions, incidents, internal, session
from rr_api.sweep import sweep
from rr_common.logging import configure_logging, get_logger
from rr_common.settings import Settings, get_settings
from rr_db.engine import make_engine, make_sessionmaker
from rr_domain.ports import Clock, SystemClock

log = get_logger(__name__)

# Raised while Postgres is restarting or failing over: the connection dropped or was refused,
# or the host name briefly stopped resolving (asyncpg raises that DNS error unwrapped).
# Saturation can also exhaust the API's local pool while Postgres is healthy.
DATABASE_DOWN = (OperationalError, InterfaceError, ConnectionError, socket.gaierror, PoolTimeout)


async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    """503, not 500, while the database is unreachable.

    Found by the simulation lab's Postgres restart: these were answered 500, which reads as a
    bug and pages someone. 503 with Retry-After says "try again shortly", which is what
    Pub/Sub (it redelivers any non-2xx) and the dashboard (it polls) do anyway.
    """
    log.warning("database_unavailable", path=request.url.path, error=type(exc).__name__)
    return JSONResponse(
        {"detail": "database unavailable, retry shortly"},
        status_code=503,
        headers={"Retry-After": "2"},
    )


async def _local_sweeper(app: FastAPI) -> None:
    """Stand in for Cloud Scheduler in the local polling stack."""
    while True:
        try:
            await sweep(app.state.sessions, app.state.clock.now())
        except Exception:
            log.exception("local_sweep_failed")
        await asyncio.sleep(60)


def create_app(settings: Settings | None = None, clock: Clock | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url, settings.db_pool_size)
        app.state.engine = engine
        app.state.sessions = make_sessionmaker(engine)
        task = None
        if settings.app_env == "local" and settings.job_dispatch == "poll":
            task = asyncio.create_task(_local_sweeper(app))
        try:
            yield
        finally:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            await engine.dispose()

    configure_logging("api", settings.log_level, json_logs=settings.app_env != "test")
    app = FastAPI(title="Rollback Referee API", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.clock = clock or SystemClock()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )
    for exc in DATABASE_DOWN:
        app.add_exception_handler(exc, database_unavailable)
    app.include_router(internal.router)
    app.include_router(incidents.router)
    app.include_router(actions.router)
    app.include_router(session.router)
    if settings.auth_mode == "dev" and settings.app_env in ("local", "test"):
        app.include_router(session.dev_router)

    @app.get("/health", tags=["meta"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def app() -> FastAPI:
    """Entry point for ``uvicorn --factory rr_api.main:app``."""
    return create_app()
