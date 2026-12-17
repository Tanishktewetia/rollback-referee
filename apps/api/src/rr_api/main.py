"""FastAPI app factory."""

from __future__ import annotations

import asyncio
import errno
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.types import ASGIApp, Receive, Scope, Send

from rr_api.read_cache import ReadCache
from rr_api.routes import actions, audit, incidents, internal, overview, session
from rr_api.sweep import sweep
from rr_common.logging import configure_logging, get_logger
from rr_common.settings import Settings, get_settings
from rr_db.engine import make_engine, make_sessionmaker
from rr_domain.ports import Clock, SystemClock

log = get_logger(__name__)

# Raised while Postgres is restarting or failing over: the connection dropped or was refused,
# or the host name briefly stopped resolving (asyncpg raises that DNS error unwrapped).
# Saturation can also exhaust the API's local pool while Postgres is healthy.
# A blackholed host gives a connect TimeoutError or an unreachable-route OSError instead.
DATABASE_DOWN = (
    OperationalError,
    InterfaceError,
    ConnectionError,
    socket.gaierror,
    PoolTimeout,
    TimeoutError,
)
# OSError covers local failures too (a missing file is a bug, not an outage): only these
# network errors mean the database can't be reached.
NETWORK_ERRNOS = frozenset(
    {errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ENETDOWN, errno.EHOSTDOWN, errno.ETIMEDOUT}
)


class DashboardReadLimit:
    """Queue dashboard requests before they compete for database connections."""

    def __init__(self, app: ASGIApp, limit: int = 40, wait_s: float = 8.0) -> None:
        self.app = app
        self.slots = asyncio.Semaphore(limit)
        # At the lab's steady 150/s across three replicas, buffer up to 8 s of
        # arrivals per replica. No waiting request holds a database connection.
        self.capacity = asyncio.Semaphore(limit + 400)
        self.wait_s = wait_s

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "GET"
            or not scope["path"].startswith("/v1/")
        ):
            await self.app(scope, receive, send)
            return
        if not self.capacity.locked():
            async with self.capacity:
                try:
                    async with asyncio.timeout(self.wait_s):
                        await self.slots.acquire()
                except TimeoutError:
                    pass
                else:
                    try:
                        await self.app(scope, receive, send)
                    finally:
                        self.slots.release()
                    return
        response = JSONResponse(
            {"detail": "dashboard busy, retry shortly"},
            status_code=503,
            headers={"Retry-After": "2"},
        )
        await response(scope, receive, send)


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


async def os_error(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, OSError) and exc.errno in NETWORK_ERRNOS:
        return await database_unavailable(request, exc)
    log.exception("unhandled_os_error", path=request.url.path, exc_info=exc)
    return JSONResponse({"detail": "Internal Server Error"}, status_code=500)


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
    limit_reads = settings.sim_read_limits and settings.app_env in ("local", "test")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Bound checkout waits before the edge times out and retries a busy replica.
        # This does not shorten queries or limit how long a transaction can run.
        engine = make_engine(
            settings.database_url,
            settings.db_pool_size,
            pool_timeout=8.0 if limit_reads else 30.0,
            # The lab cache's two lookup connections come out of the same ceiling.
            max_overflow=max(settings.db_max_overflow - 2, 0)
            if settings.dashboard_snapshot_cache
            else settings.db_max_overflow,
        )
        app.state.engine = engine
        app.state.sessions = make_sessionmaker(engine)
        cache = app.state.read_cache
        if cache is not None:
            cache.open(settings.database_url)
            app.state.read_sessions = make_sessionmaker(
                engine.execution_options(isolation_level="REPEATABLE READ")
            )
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
            if cache is not None:
                await cache.close()
            await engine.dispose()

    configure_logging("api", settings.log_level, json_logs=settings.app_env != "test")
    app = FastAPI(title="Rollback Referee API", version="0.1.0", lifespan=lifespan)
    app.state.read_cache = ReadCache() if settings.dashboard_snapshot_cache else None
    app.state.settings = settings
    app.state.clock = clock or SystemClock()
    if limit_reads:
        # Each read uses one connection. Stay within the reusable pool so a
        # flood of reads doesn't consume the overflow needed by writes and sweeps.
        # SQLAlchemy treats a pool size of zero as unbounded. Keep the lab's
        # Cloud Run concurrency ceiling in that case.
        app.add_middleware(DashboardReadLimit, limit=min(settings.db_pool_size or 40, 40))
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )
    for exc in DATABASE_DOWN:
        app.add_exception_handler(exc, database_unavailable)
    app.add_exception_handler(OSError, os_error)
    app.include_router(internal.router)
    app.include_router(incidents.router)
    app.include_router(overview.router)
    app.include_router(audit.router)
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
