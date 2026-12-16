"""``compute_features`` edge cases found by the simulation lab."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from rr_domain.features import _previous_revision, compute_features
from rr_domain.schemas import (
    MetricPoint,
    RevisionHistory,
    RevisionInfo,
    RevisionSeries,
    TrafficChange,
    TrafficTarget,
)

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


# --- rollback target with the live GCP adapter's history: one change, the current split


def _gcp_history(revisions: dict[str, int], traffic: dict[str, int]) -> RevisionHistory:
    """``revisions`` maps name -> minutes before T0 it was created."""
    split = [TrafficTarget(revision=n, percent=p) for n, p in traffic.items()]
    return RevisionHistory(
        revisions=[
            RevisionInfo(name=n, created_at=T0 - timedelta(minutes=m)) for n, m in revisions.items()
        ],
        traffic_changes=[TrafficChange(at=T0, traffic=split)],
        current_traffic=split,
        etag="e1",
    )


def test_a_newer_tag_only_revision_is_never_the_rollback_target() -> None:
    """EC-POL-011: 00043 was created after the suspect with --no-traffic. Rolling back to
    it would send 100% of traffic to code that has never served production."""
    h = _gcp_history(
        {"r-00041": 300, "r-00042": 20, "r-00043": 5},
        {"r-00041": 90, "r-00042": 10, "r-00043": 0},
    )
    assert _previous_revision(h, "r-00042") == "r-00041"


def test_the_target_is_the_revision_carrying_the_traffic_not_the_newest() -> None:
    """EC-POL-012: an abandoned 5% canary is newer than the 85% revision."""
    h = _gcp_history(
        {"r-00040": 600, "r-00041": 120, "r-00042": 20},
        {"r-00040": 85, "r-00041": 5, "r-00042": 10},
    )
    assert _previous_revision(h, "r-00042") == "r-00040"


def test_after_a_full_rollout_the_target_is_the_last_older_revision() -> None:
    h = _gcp_history(
        {"r-00040": 600, "r-00041": 120, "r-00042": 20, "r-00043": 5},
        {"r-00042": 100},
    )
    assert _previous_revision(h, "r-00042") == "r-00041"


def test_no_older_revision_means_no_target() -> None:
    h = _gcp_history({"r-00042": 20, "r-00043": 5}, {"r-00042": 100})
    assert _previous_revision(h, "r-00042") is None
