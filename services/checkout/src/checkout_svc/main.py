"""/checkout and /health; structured request logs feed the checkout_requests metric."""

from __future__ import annotations

import json
import logging
import os
import random
import sys
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

REQUEST_LOGGER_NAME = "checkout_svc.request"
_logger = logging.getLogger(REQUEST_LOGGER_NAME)


class Item(BaseModel):
    """One line item in an order."""

    sku: str
    qty: int = Field(gt=0)
    price_cents: int = Field(ge=0)


class CheckoutRequest(BaseModel):
    """Body of POST /checkout."""

    items: list[Item] = Field(min_length=1)
    test_order: bool = False


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


@dataclass(frozen=True)
class Settings:
    """Runtime configuration, normally read from the environment."""

    fault_rate: float = 0.0
    fault_message: str = "injected fault"
    dependency_url: str = "http://localhost:8082"
    dependency_timeout_s: float = 2.0
    payments_api_key: str = "test-key"
    revision: str = "local"
    random_seed: int | None = None

    @classmethod
    def from_env(cls) -> Settings:
        seed = os.environ.get("RANDOM_SEED")
        return cls(
            fault_rate=_env_float("FAULT_RATE", 0.0),
            fault_message=os.environ.get("FAULT_MESSAGE", "injected fault"),
            dependency_url=os.environ.get("DEPENDENCY_URL", "http://localhost:8082"),
            dependency_timeout_s=_env_float("DEPENDENCY_TIMEOUT_S", 2.0),
            payments_api_key=os.environ.get("PAYMENTS_API_KEY", "test-key"),
            revision=os.environ.get("K_REVISION", "local"),
            random_seed=int(seed) if seed else None,
        )


def _configure_request_logger() -> None:
    """Emit bare JSON lines on stdout (Cloud Run ships them to Cloud Logging)."""
    if not _logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        _logger.addHandler(handler)
    _logger.setLevel(logging.INFO)


def _status_class(status: int) -> str:
    return f"{status // 100}xx"


def _get_client(app: FastAPI, settings: Settings) -> httpx.AsyncClient:
    """Return app.state.http, creating it lazily (lifespan does not run under ASGITransport)."""
    client: httpx.AsyncClient | None = getattr(app.state, "http", None)
    if client is None:
        client = httpx.AsyncClient(timeout=settings.dependency_timeout_s)
        app.state.http = client
    return client


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the checkout app; settings default to the environment."""
    cfg = settings or Settings.from_env()
    rng = random.Random(cfg.random_seed)  # noqa: S311 - fault injection, not crypto
    _configure_request_logger()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        client = _get_client(app, cfg)
        try:
            yield
        finally:
            await client.aclose()

    app = FastAPI(title="checkout", lifespan=lifespan)

    @app.middleware("http")
    async def log_checkout(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path != "/checkout":
            return await call_next(request)
        start = time.monotonic()
        request.state.error = None
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
        finally:
            record: dict[str, object] = {
                "severity": "ERROR" if status >= 500 else "INFO",
                "message": "checkout_request",
                "route": "/checkout",
                "status": status,
                "status_class": _status_class(status),
                "latency_ms": round((time.monotonic() - start) * 1000, 2),
                "revision": cfg.revision,
            }
            if request.state.error:
                record["error"] = request.state.error
            _logger.log(logging.ERROR if status >= 500 else logging.INFO, json.dumps(record))
        return response

    def fail(request: Request, status: int, body: dict[str, str]) -> JSONResponse:
        request.state.error = body["error"]
        return JSONResponse(body, status_code=status)

    @app.post("/checkout", response_model=None)
    async def checkout(body: CheckoutRequest, request: Request) -> JSONResponse:
        if rng.random() < cfg.fault_rate:
            return fail(request, 500, {"error": cfg.fault_message, "revision": cfg.revision})

        total = sum(i.qty * i.price_cents for i in body.items)
        order_id = f"ord_{uuid.uuid4().hex[:12]}"
        client = _get_client(request.app, cfg)
        dep = {"dependency": "payments-stub"}
        try:
            resp = await client.post(
                f"{cfg.dependency_url}/charge",
                json={"order_id": order_id, "amount_cents": total},
                headers={"X-Api-Key": cfg.payments_api_key},
                timeout=cfg.dependency_timeout_s,
            )
        except httpx.TimeoutException:
            return fail(request, 504, {"error": "payments-stub timeout", **dep})
        except httpx.TransportError:
            return fail(request, 502, {"error": "payments-stub unavailable", **dep})

        if resp.status_code in (401, 403):
            return fail(request, 500, {"error": "invalid API key for payments-stub"})
        if resp.status_code >= 500:
            return fail(request, 502, {"error": "payments-stub unavailable", **dep})
        if resp.status_code >= 400:
            return fail(request, 502, {"error": "payments-stub rejected request", **dep})
        charge_id = str(resp.json()["charge_id"])
        return JSONResponse(
            {
                "order_id": order_id,
                "charge_id": charge_id,
                "total_cents": total,
                "revision": cfg.revision,
            }
        )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "revision": cfg.revision}

    return app


def app() -> FastAPI:
    """Factory entrypoint: `uvicorn --factory checkout_svc.main:app`."""
    return create_app()
