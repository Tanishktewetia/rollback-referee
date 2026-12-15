"""Payments stub: a shared dependency whose latency and error rate are tunable via env vars."""

from __future__ import annotations

import asyncio
import os
import random
import uuid
from typing import Annotated

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class ChargeRequest(BaseModel):
    """Body of POST /charge."""

    order_id: str
    amount_cents: int


def create_app() -> FastAPI:
    """Build the app from LATENCY_MS, ERROR_RATE, EXPECTED_API_KEY and RANDOM_SEED.

    EXPECTED_API_KEY, when set, makes /charge return 401 for any other X-Api-Key, which
    is how the config-change demo (a revision deployed with a wrong secret) fails.
    """
    latency_ms = int(os.environ.get("LATENCY_MS", "0"))
    error_rate = float(os.environ.get("ERROR_RATE", "0"))
    expected_key = os.environ.get("EXPECTED_API_KEY") or None
    seed = os.environ.get("RANDOM_SEED")
    rng = random.Random(int(seed) if seed else None)  # noqa: S311 - fault injection, not crypto

    app = FastAPI(title="payments-stub")

    @app.post("/charge", response_model=None)
    async def charge(
        body: ChargeRequest, x_api_key: Annotated[str | None, Header()] = None
    ) -> JSONResponse:
        if expected_key is not None and x_api_key != expected_key:
            return JSONResponse({"error": "invalid API key"}, status_code=401)
        if latency_ms > 0:
            await asyncio.sleep(latency_ms / 1000)
        if rng.random() < error_rate:
            return JSONResponse({"error": "payments unavailable"}, status_code=503)
        return JSONResponse({"charge_id": f"ch_{uuid.uuid4().hex[:12]}", "status": "captured"})

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


def app() -> FastAPI:
    """Factory entrypoint: `uvicorn --factory payments_stub.main:app`."""
    return create_app()
