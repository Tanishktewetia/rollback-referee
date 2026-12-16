from datetime import UTC, datetime, timedelta

import pytest

from rr_domain.recovery import (
    RecoveryConfig,
    Window,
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


def read_twice(first: list[tuple[int, int]], second: list[tuple[int, int]], at: float, gap=1.0):  # type: ignore[no-untyped-def]
    """Two verification ticks ``gap`` minutes apart; the second sees the first's windows."""
    ps = probes(True, True, True)
    earlier = run(first, ps, at - gap)
    return run(second, ps, at, previous=earlier.windows)


def test_recovered_needs_three_clean_windows_traffic_and_probes() -> None:
    r = read_twice(CLEAN, CLEAN, 8)
    assert r.outcome == "recovered" and r.final
    assert r.reasons == [
        "last 3 confirmed windows under 1.00% (0.00%, 0.00%, 0.00%)",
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


# EC-POL-019: a minute with no 5xx errors has no 5xx point at all, so a 5xx point that
# arrives late is indistinguishable from a clean minute. A window counts toward a pass
# only once two reads at least a minute apart agree on its counts.
def test_one_read_cannot_resolve() -> None:
    r = run(CLEAN, probes(True, True, True), 8)
    assert r.outcome == "pending"
    assert any("confirmed by a second read" in x for x in r.reasons)


def test_a_late_5xx_point_never_counts_as_clean() -> None:
    late = list(CLEAN)
    late[2] = (60, 30)  # 12:13's 5xx point arrived after the first read
    r = read_twice(CLEAN, late, 9)
    assert r.outcome == "pending"
    assert "12:13 changed from 60 requests / 0 5xx to 60 / 30 between reads" in r.reasons


def test_a_late_2xx_count_is_not_confirmed_either() -> None:
    partial = list(CLEAN)
    partial[2] = (30, 0)
    r = read_twice(partial, CLEAN, 9)  # 12:13 grew from 30 to 60 requests
    assert r.outcome == "pending"
    assert "12:13 changed from 30 requests / 0 5xx to 60 / 0 between reads" in r.reasons


def test_a_change_outside_the_decisive_windows_does_not_hold_up_a_pass() -> None:
    partial = list(CLEAN)
    partial[3] = (30, 0)  # 12:14 is newer than the three confirmed windows 12:11-12:13
    assert read_twice(partial, CLEAN, 9).outcome == "recovered"


def test_reads_less_than_a_minute_apart_confirm_nothing() -> None:
    assert read_twice(CLEAN, CLEAN, 8, gap=0.5).outcome == "pending"


def test_errors_in_a_window_not_yet_confirmed_still_block_a_pass() -> None:
    newest_bad = list(CLEAN)
    newest_bad[4] = (60, 30)  # 12:15 is new in the second read, and its errors are real
    r = read_twice(CLEAN, newest_bad, 9)
    assert r.outcome == "pending"
    assert any("5xx at or above 1.00%" in x for x in r.reasons)


def test_recovery_too_recent_to_confirm_is_pending_then_escalated() -> None:
    # Errors stopped at 12:17. At the deadline the newest windows (12:17-12:19) are clean,
    # but 12:19 has been read only once, and the confirmed ones still include 12:16.
    healed = [(60, 6)] * 6 + [(60, 0)] * 9
    assert read_twice(healed, healed, 12).outcome == "pending"
    r = read_twice(healed, healed, 13)
    assert r.outcome == "telemetry_unavailable"
    assert any("confirmed by a second read" in x for x in r.reasons)


def test_unconfirmed_at_the_deadline_is_never_a_pass() -> None:
    r = run(CLEAN, probes(True, True, True), 13)
    assert r.outcome == "telemetry_unavailable"
    assert any("confirmed by a second read" in x for x in r.reasons)


def test_stored_windows_round_trip_with_their_first_read() -> None:
    windows = run(CLEAN, probes(True, True, True), 8).windows
    stored = [w.to_json() for w in windows]
    assert [Window.from_json(d) for d in stored] == windows
    assert stored[0]["first_seen"] == (APPLIED + timedelta(minutes=8)).isoformat()
    legacy = {k: v for k, v in stored[0].items() if k != "first_seen"}
    assert Window.from_json(legacy).first_seen is None  # rows written before this change


def test_late_errors_between_the_confirmed_and_the_newest_windows_block_a_pass() -> None:
    late = list(CLEAN)
    late[3] = (60, 30)  # 12:14: older than the newest three (12:15-12:17), newer than 12:13
    r = read_twice(CLEAN, late, 11)
    assert r.outcome == "pending"
    assert "12:14 changed from 60 requests / 0 5xx to 60 / 30 between reads" in r.reasons
    assert any("5xx at or above 1.00% in 1 window not yet confirmed" in x for x in r.reasons)
