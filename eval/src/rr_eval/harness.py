"""Shared constants for the offline eval and the recorder: one simulated timeline."""

from __future__ import annotations

from datetime import UTC, datetime

from rr_domain.ports import ServiceRef

EVAL_T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
INVESTIGATE_AFTER_MIN = 5  # the investigation starts 5 minutes after the alert
SERVICE = ServiceRef("rr-staging", "us-central1", "staging", "checkout")
