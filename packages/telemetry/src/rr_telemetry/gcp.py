"""``GcpTelemetry``: the real ``TelemetryPort``, composed from the per-signal adapters.

Clients are created on first use inside each adapter, so importing or constructing this
class needs no credentials. Every call is bounded by ``timeout_s`` (default 10 s) and a
timeout surfaces as ``TelemetryError``, which investigations record as missing evidence.

Known limitations: see the modules it composes (``monitoring``, ``logs``, ``run_admin``,
``probes``). Nothing here has run against a live project.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import datetime

from rr_domain.ports import ServiceRef, TelemetryError
from rr_domain.schemas import ErrorGroup, ProbeResult, RevisionHistory, RevisionSeries
from rr_telemetry.logs import GcpErrorGroups
from rr_telemetry.monitoring import GcpMetrics
from rr_telemetry.probes import GcpProbeResults
from rr_telemetry.run_admin import GcpRunAdmin


class GcpTelemetry:
    def __init__(
        self,
        *,
        timeout_s: float = 10.0,
        metrics: GcpMetrics | None = None,
        errors: GcpErrorGroups | None = None,
        admin: GcpRunAdmin | None = None,
        probes: GcpProbeResults | None = None,
    ) -> None:
        self._timeout_s = timeout_s
        self._metrics = metrics or GcpMetrics()
        self._errors = errors or GcpErrorGroups()
        self._admin = admin or GcpRunAdmin()
        self._probes = probes or GcpProbeResults()

    async def _bounded[T](self, what: str, call: Awaitable[T]) -> T:
        try:
            return await asyncio.wait_for(call, self._timeout_s)
        except TimeoutError as exc:
            raise TelemetryError(f"{what}: timed out after {self._timeout_s:g}s") from exc

    async def request_series(
        self, service: ServiceRef, start: datetime, end: datetime
    ) -> list[RevisionSeries]:
        return await self._bounded(
            "request series", self._metrics.request_series(service, start, end)
        )

    async def error_groups(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ErrorGroup]:
        return await self._bounded(
            "error groups", self._errors.error_groups(service, start, end, revision)
        )

    async def revision_history(
        self, service: ServiceRef, since: datetime, until: datetime
    ) -> RevisionHistory:
        return await self._bounded(
            "revision history", self._admin.revision_history(service, since, until)
        )

    async def probe_results(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ProbeResult]:
        return await self._bounded(
            "probe results", self._probes.probe_results(service, start, end, revision)
        )
