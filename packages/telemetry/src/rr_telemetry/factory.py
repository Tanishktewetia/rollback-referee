"""Pick the telemetry adapter for one incident.

``TELEMETRY=fixture`` replays the bundle named by the alert's ``rr_fixture`` policy label,
anchored at the incident's start. ``TELEMETRY=gcp`` reads Cloud Monitoring, Logging and
the Run Admin API. ``TELEMETRY=sim`` reads the simulated region in ``sim/``. An incident
with no usable source gets an adapter whose every read
fails, so the investigation reports missing telemetry instead of crashing.
"""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache

from rr_domain.ports import ServiceRef, TelemetryError, TelemetryPort
from rr_domain.schemas import ErrorGroup, ProbeResult, RevisionHistory, RevisionSeries
from rr_telemetry.fixtures import FixtureTelemetry, load_bundle


class UnavailableTelemetry:
    def __init__(self, reason: str):
        self.reason = reason

    async def request_series(
        self, service: ServiceRef, start: datetime, end: datetime
    ) -> list[RevisionSeries]:
        raise TelemetryError(self.reason)

    async def error_groups(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ErrorGroup]:
        raise TelemetryError(self.reason)

    async def revision_history(
        self, service: ServiceRef, since: datetime, until: datetime
    ) -> RevisionHistory:
        raise TelemetryError(self.reason)

    async def probe_results(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ProbeResult]:
        raise TelemetryError(self.reason)


@lru_cache(maxsize=4)
def _sim(base_url: str) -> TelemetryPort:
    from rr_telemetry.sim import SimTelemetry

    return SimTelemetry(base_url)


@lru_cache(maxsize=1)
def _gcp() -> TelemetryPort:
    from rr_telemetry.gcp import GcpTelemetry

    return GcpTelemetry()


def telemetry_for(
    mode: str,
    *,
    fixtures_dir: str,
    fixture: str | None,
    t0: datetime,
    applied_at: datetime | None = None,
    sim_url: str = "http://simcloud:8080",
) -> TelemetryPort:
    if mode == "gcp":
        return _gcp()
    if mode == "sim":
        return _sim(sim_url)
    if not fixture:
        return UnavailableTelemetry("TELEMETRY=fixture but the alert names no rr_fixture bundle")
    try:
        bundle = load_bundle(fixtures_dir, fixture)
    except (FileNotFoundError, ValueError) as exc:
        return UnavailableTelemetry(f"fixture {fixture!r} unavailable: {exc}")
    return FixtureTelemetry(bundle, t0, applied_at=applied_at)
