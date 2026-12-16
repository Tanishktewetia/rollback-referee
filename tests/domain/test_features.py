"""``compute_features`` edge cases found by the simulation lab."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from rr_domain.features import compute_features
from rr_domain.schemas import MetricPoint, RevisionSeries

T0 = datetime(2026, 12, 16, 5, 33, tzinfo=UTC)


def _series(start: datetime, end: datetime) -> list[RevisionSeries]:
    points = []
    m = start
    while m < end:
        points.append(
            MetricPoint(start=m, end=m + timedelta(minutes=1), requests=150, errors_5xx=0)
        )
        m += timedelta(minutes=1)
    return [RevisionSeries(revision="checkout-00041", points=points)]


def test_minutes_after_the_cutoff_are_not_reported_as_gaps() -> None:
    # No bad minute before the cutoff, so the first bad minute falls back to t0, which is
    # after the cutoff. Minutes between the cutoff and t0 were never read.
    cutoff = T0 - timedelta(minutes=2, seconds=15)
    series = _series(T0 - timedelta(minutes=40), cutoff.replace(second=0))
    f = compute_features(t0=T0, cutoff=cutoff, series=series, history=None)
    assert f.first_bad_minute == T0
    assert f.data_gaps == []


def test_a_real_hole_before_the_cutoff_is_still_a_gap() -> None:
    cutoff = T0 + timedelta(minutes=2)
    series = _series(T0 - timedelta(minutes=40), T0 - timedelta(minutes=10)) + _series(
        T0 - timedelta(minutes=8), cutoff
    )
    f = compute_features(t0=T0, cutoff=cutoff, series=series, history=None)
    assert f.data_gaps == ["baseline window: 2 of 30 minutes have no metric points"]
