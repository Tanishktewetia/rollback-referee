from __future__ import annotations

from datetime import UTC, datetime, timedelta

from rr_domain.ports import ServiceRef
from rr_telemetry.fixtures import FixtureTelemetry, load_bundle
from rr_worker.evidence import Collected, collect
from rr_worker.runbooks import FileRunbooks

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SVC = ServiceRef("rr-staging", "us-central1", "staging", "checkout")


async def collected_for(name: str, minutes_after: int = 5) -> Collected:
    bundle = load_bundle("fixtures", name)
    return await collect(
        FixtureTelemetry(bundle, T0),
        FileRunbooks("runbooks"),
        SVC,
        t0=T0,
        cutoff=T0 + timedelta(minutes=minutes_after - 3),
    )
