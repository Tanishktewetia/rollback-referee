"""Tests for the checkout service using a mocked payments transport (no real network)."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

import httpx
import pytest

from checkout_svc.main import REQUEST_LOGGER_NAME, Settings, create_app

ORDER = {
    "items": [{"sku": "a", "qty": 2, "price_cents": 150}, {"sku": "b", "qty": 1, "price_cents": 50}]
}

Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler, settings: Settings | None = None) -> httpx.AsyncClient:
    app = create_app(settings or Settings(revision="rev-1", random_seed=1))
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"charge_id": "ch_abc", "status": "captured"})


async def test_checkout_success() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok(request)

    async with _client(handler) as c:
        r = await c.post("/checkout", json=ORDER)
    assert r.status_code == 200
    data = r.json()
    assert data["total_cents"] == 350
    assert data["charge_id"] == "ch_abc"
    assert data["order_id"].startswith("ord_")
    assert data["revision"] == "rev-1"
    assert seen[0].headers["X-Api-Key"] == "test-key"
    assert json.loads(seen[0].content)["amount_cents"] == 350


async def test_fault_rate_one_returns_500() -> None:
    async with _client(_ok, Settings(fault_rate=1.0, revision="bad")) as c:
        r = await c.post("/checkout", json=ORDER)
    assert r.status_code == 500
    assert r.json() == {"error": "injected fault", "revision": "bad"}


async def test_payments_timeout_returns_504() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    async with _client(handler) as c:
        r = await c.post("/checkout", json=ORDER)
    assert r.status_code == 504
    assert r.json() == {"error": "payments-stub timeout", "dependency": "payments-stub"}


async def test_payments_503_returns_502() -> None:
    async with _client(lambda _r: httpx.Response(503, json={"error": "x"})) as c:
        r = await c.post("/checkout", json=ORDER)
    assert r.status_code == 502
    assert r.json() == {"error": "payments-stub unavailable", "dependency": "payments-stub"}


async def test_payments_connection_error_returns_502() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async with _client(handler) as c:
        r = await c.post("/checkout", json=ORDER)
    assert r.status_code == 502


async def test_payments_401_returns_invalid_key() -> None:
    async with _client(lambda _r: httpx.Response(401)) as c:
        r = await c.post("/checkout", json=ORDER)
    assert r.status_code == 500
    assert r.json() == {"error": "invalid API key for payments-stub"}


async def test_empty_items_returns_422() -> None:
    async with _client(_ok) as c:
        r = await c.post("/checkout", json={"items": []})
    assert r.status_code == 422


async def test_health() -> None:
    async with _client(_ok) as c:
        r = await c.get("/health")
    assert r.json() == {"status": "ok", "revision": "rev-1"}


async def test_request_log_line(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=REQUEST_LOGGER_NAME):
        async with _client(lambda _r: httpx.Response(503)) as c:
            await c.post("/checkout", json=ORDER)
        async with _client(_ok) as c:
            await c.post("/checkout", json=ORDER)
    lines = [json.loads(r.getMessage()) for r in caplog.records if r.name == REQUEST_LOGGER_NAME]
    assert len(lines) == 2
    bad, good = lines
    assert bad["message"] == "checkout_request"
    assert bad["route"] == "/checkout"
    assert bad["status"] == 502
    assert bad["status_class"] == "5xx"
    assert bad["severity"] == "ERROR"
    assert bad["revision"] == "rev-1"
    assert bad["error"] == "payments-stub unavailable"
    assert isinstance(bad["latency_ms"], float)
    assert good["status_class"] == "2xx"
    assert good["severity"] == "INFO"
    assert "error" not in good


async def test_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAULT_RATE", "1")
    monkeypatch.setenv("K_REVISION", "checkout-00007")
    app = create_app()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(_ok))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/checkout", json=ORDER)
    assert r.status_code == 500
    assert r.json()["revision"] == "checkout-00007"
