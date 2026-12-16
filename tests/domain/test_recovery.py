from datetime import UTC, datetime, timedelta

import pytest

from rr_domain.recovery import (
    RecoveryConfig,
    build_windows,
    evaluate_recovery,
    probe_streak,
)
from rr_domain.schemas import MetricPoint, ProbeResult, RevisionSeries

APPLIED = datetime(2026, 12, 1, 12, 10, 30, tzinfo=UTC)  # mid-minute on purpose
FIRST = datetime(2026, 12, 1, 12, 11, tzinfo=UTC)


def series(per_minute: list[tuple[int, int]], skip: set[int] | None = None) -> list[RevisionSeries]:
    """Two revisions splitting each minute's load, so windows must sum across them."""
    a, b = [], []
    for i, (req, err) in enumerate(per_minute):
        if skip and i in skip:
            continue
        start = FIRST + timedelta(minutes=i)
        end = start + timedelta(minutes=1)
        a.append(MetricPoint(start=start, end=end, requests=req // 2, errors_5xx=err // 2))
        b.append(
            MetricPoint(start=start, end=end, requests=req - req // 2, errors_5xx=err - err // 2)
        )
    return [RevisionSeries(revision="r1", points=a), RevisionSeries(revision="r2", points=b)]


def probes(*passed: bool) -> list[ProbeResult]:
    return [
        ProbeResult(at=APPLIED + timedelta(minutes=i + 1), passed=p) for i, p in enumerate(passed)
    ]


def run(
    per_minute: list[tuple[int, int]], ps: list[ProbeResult], minutes_after: float, **kw: object
):  # type: ignore[no-untyped-def]
    now = APPLIED + timedelta(minutes=minutes_after)
    return evaluate_recovery(
        series=kw.pop("s", series(per_minute)),
        probes=ps,  # type: ignore[arg-type]
        observe_from=APPLIED,
        now=now,
        **kw,
    )  # type: ignore[arg-type]


CLEAN = [(60, 0)] * 15


def test_recovered_needs_three_clean_windows_traffic_and_probes() -> None:
    r = run(CLEAN, probes(True, True, True), 7)
    assert r.outcome == "recovered" and r.final
    assert r.reasons == [
        "last 3 windows under 1.00% (0.00%, 0.00%, 0.00%)",
        "180 requests across them (need 100)",
        "probe passed 3 times in a row (need 3)",
    ]
    assert r.windows[0].start == FIRST  # placement: after observe_from


def test_freshness_waits_for_the_ingestion_lag() -> None:
    r = run(CLEAN, probes(True, True, True), 5.5)  # windows end <= 12:13, only 2 complete
    assert r.outcome == "pending"
    assert "2 complete windows so far" in r.reasons[0]


def test_pending_until_the_deadline_then_failed() -> None:
    bad = [(60, 6)] * 15
    assert run(bad, probes(True, True, True), 8).outcome == "pending"
    r = run(bad, probes(True, True, True), 13)
    assert r.outcome == "recovery_failed"
    assert "5xx at or above 1.00% in 3 of the last 3 windows" in r.reasons[0]


def test_failing_probe_blocks_a_pass() -> None:
    r = run(CLEAN, probes(True, True, True, False), 13)
    assert r.outcome == "recovery_failed"
    assert r.reasons == ["probe passed 0 times in a row (need 3)"]


def test_low_traffic_is_inconclusive_never_a_pass() -> None:
    r = run([(8, 0)] * 15, probes(True, True, True), 13)
    assert r.outcome == "inconclusive_low_traffic"
    assert r.reasons[0] == "cannot confirm recovery"
    assert "24 requests across them (need 100)" in r.reasons


def test_missing_points_are_telemetry_unavailable() -> None:
    r = run(CLEAN, probes(True, True, True), 13, s=series(CLEAN, skip={8}))
    assert r.outcome == "telemetry_unavailable"
    assert any("no points" in x for x in r.reasons)


@pytest.mark.parametrize("kw", [{"telemetry_error": "monitoring 503"}, {"s": None}])
def test_read_failure_is_telemetry_unavailable_at_the_deadline(kw: dict[str, object]) -> None:
    assert run(CLEAN, probes(True, True, True), 6, **kw).outcome == "pending"
    r = run(CLEAN, probes(True, True, True), 13, **kw)
    assert r.outcome == "telemetry_unavailable"


def test_no_windows_at_all_by_the_deadline() -> None:
    r = evaluate_recovery(
        series=[], probes=[], observe_from=APPLIED, now=APPLIED + timedelta(minutes=3, seconds=40)
    )
    assert r.outcome == "pending"
    late = evaluate_recovery(
        series=None,
        probes=None,
        observe_from=APPLIED,
        now=APPLIED + timedelta(minutes=13),
        telemetry_error=None,
    )
    assert late.outcome == "telemetry_unavailable"


def test_windows_before_the_change_are_ignored_and_probe_streak_counts_back() -> None:
    w = build_windows(
        series(CLEAN),
        APPLIED - timedelta(minutes=5),
        APPLIED + timedelta(minutes=8),
        timedelta(minutes=3),
    )
    assert w[0].start == FIRST - timedelta(minutes=5) and w[0].missing
    assert w[-1].to_json()["error_rate_pct"] == 0.0
    assert w[0].to_json()["error_rate_pct"] is None
    old = ProbeResult(at=APPLIED - timedelta(minutes=1), passed=True)
    assert probe_streak([old, *probes(False, True, True)], APPLIED) == 2


def test_config_version_and_deadline() -> None:
    cfg = RecoveryConfig(version="strict", min_requests=1000)
    r = run(CLEAN, probes(True, True, True), 13, config=cfg)
    assert r.outcome == "inconclusive_low_traffic" and r.policy_version == "strict"
    assert cfg.deadline(APPLIED) == APPLIED + timedelta(minutes=13)


def test_an_empty_minute_cannot_establish_recovery() -> None:
    traffic = [(60, 0), (0, 0), (60, 0)] * 5
    ps = probes(True, True, True)
    assert run(traffic, ps, 7).outcome == "pending"
    result = run(traffic, ps, 13)
    assert result.outcome == "inconclusive_low_traffic"
    assert any("zero requests" in reason for reason in result.reasons)
