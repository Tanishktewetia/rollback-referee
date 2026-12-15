"""One simulated timeline, shared by the recorder and the offline eval.

Minute 0 is the alert's ``started_at`` (the incident's t0). Every open notification is
processed 5 minutes later (Monitoring's 2-minute duration window plus notification and
queue latency), so the investigation's evidence cutoff is t0+2 once the 3-minute metric
ingestion lag is taken off. The recorder uses the same minutes, which is what lets a
replayed model output cite the same evidence IDs the eval collects.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from rr_domain.ports import ServiceRef
from rr_telemetry.fixtures import ExpectedSpec

EVAL_T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
INVESTIGATE_AFTER_MIN = 5  # the open notification is processed at t0+5
DELAYED_BY_MIN = 5  # delivery variant delayed_5m: processed at t0+10
APPROVE_AFTER_MIN = 3  # the simulated operator approves a proposal 3 minutes after it appears
MAX_MINUTES = 45  # a fixture that hasn't settled by then is a harness failure
SERVICE = ServiceRef("rr-staging", "us-central1", "staging", "checkout")


@dataclass(frozen=True)
class Script:
    """When each notification for one fixture is delivered, in minutes after t0."""

    open_at: int
    duplicate: bool  # the open notification is delivered twice
    close_at: int | None  # when the alert's close notification is delivered
    close_first: bool  # the close is processed before the open (close_before_open)

    @property
    def investigate_at(self) -> int:
        return self.open_at


def script_for(expected: ExpectedSpec) -> Script:
    delivery = expected.delivery
    open_at = INVESTIGATE_AFTER_MIN + (DELAYED_BY_MIN if delivery == "delayed_5m" else 0)
    close_at = expected.close_alert_at_min
    close_first = delivery == "close_before_open"
    if close_at is not None and not close_first:
        # A close that "happens" before the open is processed is still delivered after it,
        # unless the fixture is the close-before-open delivery variant.
        close_at = max(close_at, open_at)
    return Script(
        open_at=open_at,
        duplicate=delivery == "duplicate",
        close_at=close_at,
        close_first=close_first,
    )
