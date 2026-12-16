"""Interfaces between the domain and the outside world.

Every port has a fake/fixture implementation (local dev, tests, eval) and a Google
Cloud implementation (staging). The domain and the apps only ever see these.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from rr_domain.schemas import (
    ErrorGroup,
    ProbeResult,
    RevisionHistory,
    RevisionSeries,
    Runbook,
    ServiceSnapshot,
    Symptom,
    TrafficTarget,
)


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass
class FakeClock:
    """A clock tests and the eval harness can move by hand."""

    current: datetime

    def now(self) -> datetime:
        return self.current

    def advance(self, **kwargs: float) -> None:
        self.current = self.current + timedelta(**kwargs)


@dataclass(frozen=True)
class ServiceRef:
    """Filled in by the server from the incident. The model never names these."""

    project: str
    region: str
    env: str
    name: str


class TelemetryError(RuntimeError):
    """A telemetry read failed. Investigations record it as missing evidence."""


class TelemetryPort(Protocol):
    async def request_series(
        self, service: ServiceRef, start: datetime, end: datetime
    ) -> list[RevisionSeries]:
        """Per-revision 1-minute request/5xx/latency points for [start, end)."""
        ...

    async def error_groups(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ErrorGroup]: ...

    async def revision_history(
        self, service: ServiceRef, since: datetime, until: datetime
    ) -> RevisionHistory: ...

    async def probe_results(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ProbeResult]: ...


class RunbookPort(Protocol):
    def lookup(self, service: str, symptom: Symptom) -> Runbook | None: ...


@dataclass
class Operation:
    name: str
    done: bool
    error: str | None = None


class RunAdminError(RuntimeError):
    """The provider rejected the request or a read failed."""


class EtagMismatch(RunAdminError):
    """The service changed since the snapshot; the write was rejected."""


class RunAdminTimeout(RuntimeError):
    """The call timed out or its effect is unknown. Reconcile before retrying a write."""


class RunAdminPort(Protocol):
    async def get_service(self, service: ServiceRef) -> ServiceSnapshot: ...

    async def update_traffic(
        self, service: ServiceRef, traffic: list[TrafficTarget], etag: str
    ) -> Operation:
        """Start the traffic update, conditioned on ``etag``."""
        ...

    async def wait_operation(self, name: str, timeout_s: float) -> Operation: ...

    async def get_operation(self, name: str) -> Operation: ...


@dataclass
class ModelUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass
class ModelResult:
    """Raw model output plus the bookkeeping stored on the investigation row."""

    text: str
    model_id: str
    usage: ModelUsage = field(default_factory=ModelUsage)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


class ModelError(RuntimeError):
    pass
