"""FastAPI app factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from rr_api.routes import actions, incidents, internal, session
from rr_common.logging import configure_logging
from rr_common.settings import Settings, get_settings
from rr_db.engine import make_engine, make_sessionmaker
from rr_domain.ports import Clock, SystemClock


def create_app(settings: Settings | None = None, clock: Clock | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url, settings.db_pool_size)
        app.state.engine = engine
        app.state.sessions = make_sessionmaker(engine)
        yield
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
