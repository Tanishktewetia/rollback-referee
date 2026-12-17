"""Every gate of the policy engine, one failure at a time, plus the all-pass case."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from rr_domain.features import Features, WindowStats
from rr_domain.policy import (
    PolicyConfig,
    PolicyInput,
    ServiceView,
    evaluate,
    policy_for,
    probe_streak,
)
from rr_domain.schemas import (
    Cause,
    Confidence,
    Hypothesis,
    InvestigationReport,
    Outcome,
    ProbeResult,
    RevisionHistory,
    RevisionInfo,
    Runbook,
    Symptom,
    TrafficTarget,
)

NOW = datetime(2026, 12, 1, 12, 5, tzinfo=UTC)
NEW, OLD = "checkout-00042-vop", "checkout-00041-kix"


def _stat(rev: str, requests: int, errors: int) -> WindowStats:
    return WindowStats(rev, "incident", NOW, NOW, requests, errors, None, 10, 10)


def features(**kw: Any) -> Features:
    base: dict[str, Any] = dict(
        t0=NOW,
        cutoff=NOW,
        first_bad_minute=NOW,
        baseline_start=NOW,
        baseline_end=NOW,
        incident_start=NOW,
        incident_end=NOW,
        newest_revision=NEW,
        previous_revision=OLD,
        current_traffic=[
            TrafficTarget(revision=NEW, percent=50),
            TrafficTarget(revision=OLD, percent=50),
        ],
        last_traffic_shift_at=NOW,
        minutes_from_shift_to_first_bad=3.0,
        stats=[_stat(NEW, 800, 140), _stat(OLD, 800, 1)],
        spike_on_all_revisions=False,
        shared_spike_revisions=[],
        low_sample_revisions=[],
    )
    base.update(kw)
    return Features(**base)


def report(**kw: Any) -> InvestigationReport:
    top = Hypothesis(
        cause=kw.pop("cause", Cause.REVISION_REGRESSION),
        statement="new revision fails",
        supporting_evidence_ids=kw.pop("support", ["ev-revision_metrics-1"]),
        contradicting_evidence_ids=kw.pop("contra", []),
        confidence=Confidence.HIGH,
    )
    other = Hypothesis(cause=Cause.SHARED_DEPENDENCY, statement="dep", confidence=Confidence.LOW)
    return InvestigationReport(
        outcome=kw.pop("outcome", Outcome.LIKELY_CAUSE),
        hypotheses=kw.pop("hypotheses", [top, other]),
        suspect_revision=kw.pop("suspect", NEW),
    )


def history(labels: dict[str, str] | None = None) -> RevisionHistory:
    lab = {"rollback-compatible": "true"} if labels is None else labels
    return RevisionHistory(
        revisions=[
            RevisionInfo(name=NEW, created_at=NOW),
            RevisionInfo(name=OLD, created_at=NOW - timedelta(days=1), labels=lab),
        ],
        traffic_changes=[],
        current_traffic=[
            TrafficTarget(revision=NEW, percent=50),
            TrafficTarget(revision=OLD, percent=50),
        ],
        etag="etag-1",
    )


RUNBOOK = Runbook(
    id="checkout-5xx", service="checkout", symptom=Symptom.FIVE_XX_SPIKE, version="abc123"
)


def inp(**kw: Any) -> PolicyInput:
    base: dict[str, Any] = dict(
        report=report(),
        features=features(),
        service=ServiceView(registered=True, env="staging", rollback_enabled=True),
        history=history(),
        probes=[],
        runbook=RUNBOOK,
        evidence_kinds={"ev-cross_revision_errors-1": "cross_revision_errors"},
        action_in_flight=False,
        now=NOW,
    )
    base.update(kw)
    return PolicyInput(**base)


def test_all_gates_pass() -> None:
    r = evaluate(inp())
    assert r.eligible and r.reasons == []
    assert (r.suspect_revision, r.target_revision, r.policy_version) == (NEW, OLD, "v1")
    assert r.passed == [
        "scope",
        "telemetry",
        "diagnosis",
        "revision_signal",
        "target_health",
        "compatibility",
        "runbook",
        "no_concurrent_change",
    ]


def test_config_change_is_also_eligible() -> None:
    assert evaluate(inp(report=report(cause=Cause.CONFIG_CHANGE))).eligible


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"service": ServiceView(False, "staging", True)}, "not registered"),
        ({"service": ServiceView(True, "prod", True)}, "env is prod"),
        ({"service": ServiceView(True, "staging", False)}, "rollback is not enabled"),
        (
            {"features": features(telemetry_failures=["error_groups: timeout"])},
            "telemetry read failed (error_groups: timeout)",
        ),
        ({"features": features(data_gaps=["checkout-00042-vop 12:01"])}, "1 gaps"),
        (
            {"report": report(outcome=Outcome.INSUFFICIENT_EVIDENCE)},
            "outcome is insufficient_evidence",
        ),
        ({"report": report(hypotheses=[])}, "no hypotheses"),
        ({"report": report(cause=Cause.SHARED_DEPENDENCY)}, "top hypothesis is shared_dependency"),
        ({"report": report(support=[])}, "no supporting evidence"),
        (
            {"report": report(contra=["ev-cross_revision_errors-1"])},
            "errors on other revisions contradict",
        ),
        ({"report": report(suspect=None)}, "names no suspect"),
        ({"report": report(suspect=OLD)}, f"suspect {OLD} is not the newest"),
        (
            {"features": features(spike_on_all_revisions=True, shared_spike_revisions=[NEW, OLD])},
            "errors rose on every serving revision",
        ),
        ({"features": features(previous_revision=None)}, "no previous revision"),
        (
            {"features": features(stats=[_stat(NEW, 800, 140)])},
            f"previous revision {OLD} served no requests",
        ),
        (
            {"features": features(stats=[_stat(NEW, 800, 400), _stat(OLD, 800, 40)])},
            "previous revision error rate is 5.00%",
        ),
        ({"features": features(stats=[_stat(NEW, 800, 6), _stat(OLD, 800, 4)])}, "is not 5x"),
        ({"history": None}, f"target revision {OLD} not found"),
        (
            {"features": features(stats=[_stat(NEW, 800, 140), _stat(OLD, 4, 0)])},
            "previous revision served 4 requests (need 50) and passed 0 probes in a row (need 5)",
        ),
        ({"history": history(labels={})}, "not labelled rollback-compatible=true"),
        (
            {
                "history": history(
                    labels={"rollback-compatible": "true", "migration-blocks-rollback": "true"}
                )
            },
            "a migration blocks rolling back",
        ),
        ({"runbook": None}, "no runbook"),
        ({"action_in_flight": True}, "another action for this service"),
    ],
)
def test_each_gate_blocks(change: dict[str, Any], reason: str) -> None:
    r = evaluate(inp(**change))
    assert r.outcome == "blocked"
    assert any(reason in x for x in r.reasons), r.reasons
    assert all(x.startswith("Blocked: ") for x in r.reasons)
    # The checks carry the same verdict: every reason belongs to exactly one failed gate,
    # and the gates that passed are the ones listed in ``passed``.
    assert [c.gate for c in r.checks if c.ok] == r.passed
    assert [p for c in r.checks for p in c.problems] == r.reasons
    assert all(not c.ok for c in r.checks if c.problems)


def test_every_gate_records_what_it_measured() -> None:
    r = evaluate(inp())
    assert [c.gate for c in r.checks] == r.passed and all(c.ok for c in r.checks)
    assert all(c.facts for c in r.checks), [c.gate for c in r.checks if not c.facts]
    signal = {f.label: (f.observed, f.required) for f in r.checks[3].facts}
    assert signal["Suspect error rate"] == ("17.50%", None)
    assert signal["Previous error rate"] == ("0.12%", "under 1.00%")
    assert signal["Suspect vs previous"] == ("140.0x", "5x+")
    assert signal["Suspect requests"] == ("800", "50+")
    health = {f.label: f.observed for f in r.checks[4].facts}
    assert health == {"Target revision": OLD, "Target requests": "800", "Target probe streak": "0"}


def test_a_blocked_gate_names_the_number_that_failed() -> None:
    r = evaluate(inp(features=features(stats=[_stat(NEW, 800, 6), _stat(OLD, 800, 4)])))
    signal = next(c for c in r.checks if c.gate == "revision_signal")
    assert not signal.ok
    assert {f.label: f.observed for f in signal.facts}["Suspect vs previous"] == "1.5x"
    assert signal.problems == [x for x in r.reasons if "is not 5x" in x]


def test_checks_survive_strict_json_when_the_previous_revision_had_no_errors() -> None:
    # The usual demo case: a ratio of infinity must not reach the audit row as Infinity.
    r = evaluate(inp(features=features(stats=[_stat(NEW, 800, 140), _stat(OLD, 800, 0)])))
    assert r.eligible
    body = json.dumps([c.to_json() for c in r.checks], allow_nan=False)
    assert '"observed": "no errors before"' in body


def test_ratio_with_clean_previous_and_zero_errors_on_both_is_blocked() -> None:
    r = evaluate(inp(features=features(stats=[_stat(NEW, 800, 0), _stat(OLD, 800, 0)])))
    assert any("is not 5x" in x for x in r.reasons)


def test_low_traffic_target_passes_with_five_probes_in_a_row() -> None:
    probes = [
        ProbeResult(at=NOW - timedelta(minutes=m), revision=OLD, passed=True) for m in range(1, 6)
    ]
    f = features(stats=[_stat(NEW, 800, 140), _stat(OLD, 4, 0)])
    assert evaluate(inp(features=f, probes=probes)).eligible


def test_probe_streak_counts_back_from_the_latest_and_ignores_old_or_other_probes() -> None:
    since = NOW - timedelta(minutes=15)
    probes = [
        ProbeResult(at=NOW - timedelta(minutes=30), revision=OLD, passed=True),  # too old
        ProbeResult(at=NOW - timedelta(minutes=4), revision=OLD, passed=False),
        ProbeResult(at=NOW - timedelta(minutes=3), revision=OLD, passed=True),
        ProbeResult(at=NOW - timedelta(minutes=2), revision=NEW, passed=True),  # other rev
        ProbeResult(at=NOW - timedelta(minutes=1), revision=OLD, passed=True),
    ]
    assert probe_streak(probes, OLD, since) == 2


def test_every_failing_gate_is_reported() -> None:
    r = evaluate(inp(runbook=None, action_in_flight=True, history=history(labels={})))
    assert len(r.reasons) == 3


def test_thresholds_come_from_the_config() -> None:
    strict = replace(PolicyConfig(), version="strict", min_ratio=1000.0)
    r = evaluate(inp(), strict)
    assert r.policy_version == "strict" and not r.eligible
    assert policy_for("nope") is policy_for("v1")


def test_exact_fivefold_ratio_is_eligible() -> None:
    f = features(stats=[_stat(NEW, 105, 5), _stat(OLD, 105, 1)])
    assert f.newest_vs_previous_ratio() == 5
    assert evaluate(inp(features=f)).eligible


@pytest.mark.parametrize("position", [0, 1])
@pytest.mark.parametrize("marker", ["true", "TRUE", "unknown", ""])
def test_migration_marker_on_either_revision_blocks(position: int, marker: str) -> None:
    revisions = history()
    revisions.revisions[position].labels["migration-blocks-rollback"] = marker
    result = evaluate(inp(history=revisions))
    assert not result.eligible
    assert any("migration" in reason for reason in result.reasons)


def test_explicit_no_migration_marker_allows_rollback() -> None:
    revisions = history()
    for revision in revisions.revisions:
        revision.labels["migration-blocks-rollback"] = "false"
    assert evaluate(inp(history=revisions)).eligible


@pytest.mark.parametrize(("served", "errors"), [(1, 1), (2, 1), (49, 49)])
def test_a_suspect_with_too_few_requests_is_not_evidence(served: int, errors: int) -> None:
    # EC-POL-006: one request that errored (a client abort will do) is a 100% error rate
    # and passes the ratio gate, yet says nothing about the revision.
    f = features(stats=[_stat(NEW, served, errors), _stat(OLD, 800, 0)])
    result = evaluate(inp(features=f))
    assert not result.eligible
    assert any(f"served {served} requests in the incident window" in r for r in result.reasons)


def test_a_suspect_at_the_minimum_sample_can_be_rolled_back() -> None:
    assert evaluate(inp(features=features(stats=[_stat(NEW, 50, 10), _stat(OLD, 800, 0)]))).eligible
