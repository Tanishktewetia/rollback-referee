"""Adapters for the simulated Cloud Run region in ``sim/`` (``TELEMETRY=sim``, ``RUN_ADMIN=sim``).

The simulator (``rr_sim.cloud``) serves real checkout traffic through a load balancer,
records per-revision 1-minute buckets, error groups and probe results, and owns each
service's traffic split, etag and long-running operations. These two classes are thin
HTTP clients for it. They map its answers onto the same exceptions the Google adapters
raise, so the worker and executor take exactly the code paths they take in production:

- telemetry: any non-2xx, timeout or transport error becomes ``TelemetryError``
- run admin: 409/412 -> ``EtagMismatch``; timeouts, 503 and 504 -> ``RunAdminTimeout``
  as do 5xx and lost or invalid responses to a traffic write. The executor reconciles
  uncertain writes. Other HTTP failures become ``RunAdminError``.

The settings guard refuses ``sim`` outside ``APP_ENV=local``/``test``.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any

import httpx

from rr_domain.ports import (
    EtagMismatch,
    Operation,
    RunAdminError,
    RunAdminTimeout,
    ServiceRef,
    TelemetryError,
)
from rr_domain.schemas import (
    ErrorGroup,
    ProbeResult,
    RevisionHistory,
    RevisionSeries,
    ServiceSnapshot,
    TrafficTarget,
)


def _path(service: ServiceRef) -> str:
    return f"{service.project}/{service.region}/{service.name}"


def _iso(dt: datetime) -> str:
    return dt.isoformat()


class SimTelemetry:
    def __init__(
        self, base_url: str, *, timeout_s: float = 5.0, client: httpx.AsyncClient | None = None
    ) -> None:
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=timeout_s)

    async def _get(self, what: str, service: ServiceRef, params: dict[str, str]) -> Any:
        url = f"/v2/telemetry/{_path(service)}/{what}"
        try:
            resp = await self._client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise TelemetryError(f"sim {what} read failed: {type(exc).__name__}") from exc
        if resp.status_code != 200:
            raise TelemetryError(f"sim {what} read failed: HTTP {resp.status_code}")
        return resp.json()

    async def request_series(
        self, service: ServiceRef, start: datetime, end: datetime
    ) -> list[RevisionSeries]:
        data = await self._get("series", service, {"start": _iso(start), "end": _iso(end)})
        return [RevisionSeries.model_validate(s) for s in data]

    async def error_groups(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ErrorGroup]:
        params = {"start": _iso(start), "end": _iso(end)}
        if revision:
            params["revision"] = revision
        data = await self._get("errors", service, params)
        return [ErrorGroup.model_validate(g) for g in data]

    async def revision_history(
        self, service: ServiceRef, since: datetime, until: datetime
    ) -> RevisionHistory:
        data = await self._get("history", service, {"since": _iso(since), "until": _iso(until)})
        return RevisionHistory.model_validate(data)

    async def probe_results(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ProbeResult]:
        params = {"start": _iso(start), "end": _iso(end)}
        if revision:
            params["revision"] = revision
        data = await self._get("probes", service, params)
        return [ProbeResult.model_validate(p) for p in data]


class SimRunAdmin:
    def __init__(
        self,
        base_url: str,
        *,
        timeout_s: float = 10.0,
        poll_interval_s: float = 1.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=timeout_s)
        self._poll_interval_s = poll_interval_s

    async def _call(self, what: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            resp = await self._client.request(method, url, **kwargs)
        except httpx.TimeoutException as exc:
            raise RunAdminTimeout(f"{what} timed out; effect unknown") from exc
        except httpx.HTTPError as exc:
            if method == "POST":
                raise RunAdminTimeout(f"{what}: {type(exc).__name__}; effect unknown") from exc
            raise RunAdminError(f"{what} failed: {type(exc).__name__}") from exc
        if resp.status_code in (409, 412):
            raise EtagMismatch(f"{what} rejected: {_detail(resp)}")
        if resp.status_code in (503, 504) or (method == "POST" and resp.is_server_error):
            raise RunAdminTimeout(f"{what} got HTTP {resp.status_code}; effect unknown")
        if resp.status_code >= 400:
            raise RunAdminError(f"{what} failed: HTTP {resp.status_code} {_detail(resp)}")
        return resp

    async def get_service(self, service: ServiceRef) -> ServiceSnapshot:
        resp = await self._call("get_service", "GET", f"/v2/admin/{_path(service)}")
        try:
            return ServiceSnapshot.model_validate(resp.json())
        except ValueError as exc:  # not JSON, or not a service (ValidationError)
            raise RunAdminError(f"get_service: unreadable response ({type(exc).__name__})") from exc

    async def update_traffic(
        self, service: ServiceRef, traffic: list[TrafficTarget], etag: str
    ) -> Operation:
        resp = await self._call(
            "update_traffic",
            "POST",
            f"/v2/admin/{_path(service)}/traffic",
            json={"etag": etag, "traffic": [t.model_dump() for t in traffic]},
        )
        try:
            return _operation(resp.json())
        except (ValueError, KeyError, TypeError) as exc:
            raise RunAdminTimeout("invalid update_traffic response; effect unknown") from exc

    async def get_operation(self, name: str) -> Operation:
        resp = await self._call("get_operation", "GET", f"/v2/{name}")
        try:
            return _operation(resp.json())
        except (ValueError, KeyError, TypeError) as exc:
            raise RunAdminError(
                f"get_operation: unreadable response ({type(exc).__name__})"
            ) from exc

    async def wait_operation(self, name: str, timeout_s: float) -> Operation:
        deadline = time.monotonic() + timeout_s
        while True:
            op = await self.get_operation(name)
            if op.done:
                return op
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RunAdminTimeout(f"operation {name} not done after {timeout_s}s")
            await asyncio.sleep(min(self._poll_interval_s, remaining))


def _operation(data: dict[str, Any]) -> Operation:
    return Operation(name=str(data["name"]), done=bool(data["done"]), error=data.get("error"))


def _detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200]
    if isinstance(body, dict) and "detail" in body:
        return str(body["detail"])[:200]
    return str(body)[:200]


__all__ = ["SimRunAdmin", "SimTelemetry"]
