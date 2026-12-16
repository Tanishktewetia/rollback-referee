"""State of the simulated Cloud Run region.

A *service* has revisions, a traffic split with an etag and a generation, and a history
of every traffic change (real Cloud Run keeps none; the simulator can, and the history
is what ``revision_history`` reads). A *revision* is one deployed commit: an in-process
instance of the real checkout app (``checkout_svc.create_app``) configured with that
commit's behaviour, reached through an ASGI transport. Its dependency calls go to this
service's own simulated payments dependency, so a dependency outage hits every revision
of one service and nothing else.

Everything the load balancer sees is recorded in 1-minute buckets per revision, the
error bodies of 5xx answers become error groups, and probe results are kept per run.
"""

from __future__ import annotations

import hashlib
import logging
import random
import secrets
import statistics
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse

from checkout_svc.main import REQUEST_LOGGER_NAME
from checkout_svc.main import Settings as CheckoutSettings
from checkout_svc.main import create_app as create_checkout
from rr_domain.schemas import ProbeResult

MINUTE = timedelta(minutes=1)


def now_utc() -> datetime:
    return datetime.now(UTC)


def minute_of(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


@dataclass
class Behavior:
    """What a commit does once it serves traffic."""

    fault_rate: float = 0.0
    fault_message: str = "injected fault"
    payments_api_key: str = "sim-key-1"


@dataclass
class DependencyFaults:
    """The service's payments dependency (shared by all its revisions)."""

    error_rate: float = 0.0
    expected_api_key: str = "sim-key-1"


@dataclass
class Revision:
    name: str
    created_at: datetime
    commit: str
    message: str
    author: str
    behavior: Behavior
    env: dict[str, str]
    labels: dict[str, str]
    client: httpx.AsyncClient

    @property
    def image(self) -> str:
        return f"sim.local/checkout@sha256:{hashlib.sha256(self.commit.encode()).hexdigest()[:12]}"

    @property
    def env_fingerprint(self) -> str:
        items = "\n".join(f"{k}={v}" for k, v in sorted(self.env.items()))
        return hashlib.sha256(items.encode()).hexdigest()[:12]

    def info(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "created_at": self.created_at.isoformat(),
            "image": self.image,
            "env_fingerprint": self.env_fingerprint,
            "labels": self.labels,
        }


@dataclass
class Bucket:
    requests: int = 0
    errors: int = 0
    latencies: list[float] = field(default_factory=list)

    def p95(self) -> float | None:
        if not self.latencies:
            return None
        if len(self.latencies) < 2:
            return self.latencies[0]
        return statistics.quantiles(self.latencies, n=20)[-1]


@dataclass
class Operation:
    name: str
    done_at: datetime
    error: str | None = None


@dataclass
class ServiceFaults:
    telemetry_down: bool = False  # every telemetry read answers 503
    gap_minutes: set[datetime] = field(default_factory=set)  # minutes dropped from series
    timeout_next_update: bool = False  # apply the write, then answer too late
    fail_next_update: bool = False  # reject the write with a 500


@dataclass
class AlertState:
    open_incident: str | None = None
    opened_at: datetime | None = None
    counter: int = 0
    sent: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SimService:
    project: str
    region: str
    name: str
    rps: float
    created_at: datetime
    revisions: dict[str, Revision] = field(default_factory=dict)
    traffic: dict[str, int] = field(default_factory=dict)
    traffic_changes: list[tuple[datetime, dict[str, int]]] = field(default_factory=list)
    etag: str = field(default_factory=lambda: f"etag-{secrets.token_hex(4)}")
    generation: int = 0
    buckets: dict[tuple[str, datetime], Bucket] = field(default_factory=dict)
    errors: dict[tuple[str, str, datetime], int] = field(default_factory=dict)
    error_examples: dict[tuple[str, str], str] = field(default_factory=dict)
    probes: list[ProbeResult] = field(default_factory=list)
    dependency: DependencyFaults = field(default_factory=DependencyFaults)
    faults: ServiceFaults = field(default_factory=ServiceFaults)
    alert: AlertState = field(default_factory=AlertState)
    updates: int = 0  # successful traffic writes through the admin API
    backfilled_until: datetime | None = None
    dependency_app: FastAPI | None = None

    @property
    def key(self) -> str:
        return f"{self.project}/{self.region}/{self.name}"

    # ---------------------------------------------------------------- traffic

    def set_traffic(self, traffic: dict[str, int], at: datetime) -> None:
        clean = {r: p for r, p in traffic.items() if p > 0}
        if sum(clean.values()) != 100:
            raise ValueError(f"traffic must sum to 100, got {clean}")
        unknown = [r for r in clean if r not in self.revisions]
        if unknown:
            raise KeyError(f"unknown revisions {unknown}")
        self.traffic = clean
        self.traffic_changes.append((at, dict(clean)))
        self.etag = f"etag-{secrets.token_hex(4)}"
        self.generation += 1

    def pick_revision(self, rng: random.Random) -> str:
        roll = rng.uniform(0, 100)
        acc = 0.0
        for rev, pct in self.traffic.items():
            acc += pct
            if roll < acc:
                return rev
        return next(iter(self.traffic))

    def stable_revision(self) -> str | None:
        return max(self.traffic, key=lambda r: self.traffic[r]) if self.traffic else None

    def next_revision_name(self) -> str:
        n = len(self.revisions) + 41
        return f"{self.name}-{n:05d}-{secrets.token_hex(2)[:3]}"

    # -------------------------------------------------------------- recording

    def record(
        self, revision: str, at: datetime, status: int, latency_ms: float, error: str | None
    ) -> None:
        b = self.buckets.setdefault((revision, minute_of(at)), Bucket())
        b.requests += 1
        if len(b.latencies) < 2000:
            b.latencies.append(latency_ms)
        if status >= 500:
            b.errors += 1
            message = (error or f"HTTP {status}")[:200]
            k = (revision, message, minute_of(at))
            self.errors[k] = self.errors.get(k, 0) + 1
            self.error_examples.setdefault((revision, message), message)

    def minute_totals(self, minute: datetime) -> tuple[int, int]:
        req = err = 0
        for (_rev, m), b in self.buckets.items():
            if m == minute:
                req += b.requests
                err += b.errors
        return req, err

    def snapshot(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "etag": self.etag,
            "generation": self.generation,
            "traffic": [{"revision": r, "percent": p} for r, p in self.traffic.items()],
            "revisions": [
                r.info() for r in sorted(self.revisions.values(), key=lambda r: r.created_at)
            ],
        }


def dependency_app(service: SimService) -> FastAPI:
    """The service's payments dependency; faults are read on every call."""
    app = FastAPI(title=f"payments for {service.key}")
    rng = random.Random()  # noqa: S311 - fault injection, not crypto

    @app.post("/charge", response_model=None)
    async def charge(x_api_key: str | None = Header(default=None)) -> JSONResponse:
        dep = service.dependency
        if x_api_key != dep.expected_api_key:
            return JSONResponse({"error": "invalid API key"}, status_code=401)
        if rng.random() < dep.error_rate:
            return JSONResponse({"error": "payments unavailable"}, status_code=503)
        return JSONResponse({"charge_id": f"ch_{uuid.uuid4().hex[:12]}", "status": "captured"})

    return app


def build_revision(
    service: SimService,
    *,
    name: str,
    created_at: datetime,
    commit: str,
    message: str,
    author: str,
    behavior: Behavior,
    labels: dict[str, str] | None = None,
) -> Revision:
    if service.dependency_app is None:
        service.dependency_app = dependency_app(service)
    cfg = CheckoutSettings(
        fault_rate=behavior.fault_rate,
        fault_message=behavior.fault_message,
        dependency_url="http://payments.internal",
        dependency_timeout_s=2.0,
        payments_api_key=behavior.payments_api_key,
        revision=name,
    )
    app = create_checkout(cfg)
    logging.getLogger(REQUEST_LOGGER_NAME).setLevel(logging.CRITICAL)  # the LB records requests
    # The checkout app reuses app.state.http when set: point it at this service's
    # simulated dependency instead of the network.
    app.state.http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=service.dependency_app),
        base_url="http://payments.internal",
        timeout=2.0,
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=f"http://{name}", timeout=10.0
    )
    # The image carries the code (and so the fault rate); env carries config. The API
    # key is represented by a digest, the way a secret reference would be.
    env = {
        "PAYMENTS_API_KEY": "secret:"
        + hashlib.sha256(behavior.payments_api_key.encode()).hexdigest()[:8],
        "DEPENDENCY_URL": "http://payments.internal",
    }
    return Revision(
        name=name,
        created_at=created_at,
        commit=commit,
        message=message,
        author=author,
        behavior=behavior,
        env=env,
        labels={"rollback-compatible": "true", "commit": commit[:12], **(labels or {})},
        client=client,
    )
