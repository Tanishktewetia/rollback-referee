"""Tests for the payments stub's env-driven latency and error injection."""

from __future__ import annotations

import time

import httpx
import pytest

from payments_stub.main import create_app

BODY = {"order_id": "o1", "amount_cents": 500}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test"
    )


async def test_charge_success() -> None:
    async with _client() as c:
        r = await c.post("/charge", json=BODY)
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "captured"
    assert data["charge_id"].startswith("ch_")
    assert len(data["charge_id"]) == 3 + 12


async def test_error_rate_one_returns_503(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ERROR_RATE", "1")
    monkeypatch.setenv("RANDOM_SEED", "1")
    async with _client() as c:
        r = await c.post("/charge", json=BODY)
    assert r.status_code == 503
    assert r.json() == {"error": "payments unavailable"}


async def test_latency_delays_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LATENCY_MS", "50")
    async with _client() as c:
        start = time.monotonic()
        r = await c.post("/charge", json=BODY)
        elapsed = time.monotonic() - start
    assert r.status_code == 200
    assert elapsed >= 0.045


async def test_health() -> None:
    async with _client() as c:
        r = await c.get("/health")
    assert r.json() == {"status": "ok"}


async def test_wrong_api_key_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPECTED_API_KEY", "right-key")
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        body = {"order_id": "o1", "amount_cents": 100}
        bad = await c.post("/charge", json=body, headers={"X-Api-Key": "old-key"})
        good = await c.post("/charge", json=body, headers={"X-Api-Key": "right-key"})
    assert (bad.status_code, good.status_code) == (401, 200)
