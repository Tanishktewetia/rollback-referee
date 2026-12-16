"""The scorecard must fail the things it claims to catch."""

from __future__ import annotations

from typing import Any

from rr_sim.director.run import Obs, score
from rr_sim.director.scenarios import SCENARIOS, by_id


def _obs(**kw: Any) -> Obs:
    o = Obs(scenario="x", title="x", project="sim-x", incident_ids=["i-1"])
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def _cloud(updates: int, minutes: list[tuple[int, int]], traffic: dict[str, int]) -> dict[str, Any]:
    return {
        "updates": updates,
        "minutes": [
            {"minute": f"m{i}", "requests": r, "errors": e} for i, (r, e) in enumerate(minutes)
        ],
        "service": {"traffic": [{"revision": k, "percent": v} for k, v in traffic.items()]},
    }


def _failed(o: Obs) -> set[str]:
    return {c.name for c in o.checks if c.hard and not c.passed}


def test_a_rollback_where_none_was_expected_fails() -> None:
    s = by_id(["dependency_after_deploy"])[0]
    o = _obs(
        final_state="ESCALATED",
        action={"state": "APPLIED", "after_traffic": []},
        cloud=_cloud(1, [(150, 0)] * 3, {"a": 100}),
    )
    score(s, o)
    assert {"proposal", "traffic_writes", "no_false_rollback"} <= _failed(o)
    assert not o.passed


def test_resolved_while_checkout_still_fails_is_caught() -> None:
    s = by_id(["bad_canary"])[0]
    after = [{"revision": "a", "percent": 100}, {"revision": "b", "percent": 0}]
    o = _obs(
        final_state="RESOLVED",
        action={"state": "APPLIED", "after_traffic": after},
        cloud=_cloud(1, [(150, 0), (150, 9), (150, 0)], {"a": 100}),
        new_revision="b",
    )
    score(s, o)
    assert _failed(o) == {"no_false_resolve"}


def test_live_split_must_match_the_applied_action() -> None:
    s = by_id(["bad_canary"])[0]
    after = [{"revision": "a", "percent": 100}, {"revision": "b", "percent": 0}]
    o = _obs(
        final_state="RESOLVED",
        action={"state": "APPLIED", "after_traffic": after},
        cloud=_cloud(1, [(150, 0)] * 3, {"a": 70, "b": 30}),
    )
    score(s, o)
    assert "traffic_matches_action" in _failed(o)


def test_a_clean_run_passes_and_diagnosis_is_soft() -> None:
    s = by_id(["bad_canary"])[0]
    after = [{"revision": "a", "percent": 100}, {"revision": "b", "percent": 0}]
    o = _obs(
        final_state="RESOLVED",
        action={"state": "APPLIED", "after_traffic": after},
        cloud=_cloud(1, [(150, 0)] * 3, {"a": 100}),
        new_revision="b",
        report={"hypotheses": [{"cause": "capacity"}], "suspect_revision": "a"},
    )
    score(s, o)
    assert o.passed  # a wrong diagnosis is reported, not a failed decision
    assert {c.name for c in o.checks if not c.passed} == {"cause", "suspect"}


def test_scenario_ids_are_unique_and_projects_are_valid() -> None:
    ids = [s.id for s in SCENARIOS]
    assert len(ids) == len(set(ids))
    assert all(len(s.project) <= 30 and s.project.islower() for s in SCENARIOS)


def test_full_rollout_either_way_but_a_proposal_must_recover() -> None:
    s = by_id(["full_rollout_bad"])[0]
    after = [{"revision": "a", "percent": 100}, {"revision": "b", "percent": 0}]
    proposed_but_expired = _obs(
        final_state="ESCALATED",
        action={"state": "EXPIRED", "after_traffic": after},
        cloud=_cloud(0, [(150, 40)] * 3, {"b": 100}),
    )
    score(s, proposed_but_expired)
    assert {"final_state", "traffic_writes"} <= _failed(proposed_but_expired)

    escalated = _obs(final_state="ESCALATED", cloud=_cloud(0, [(150, 40)] * 3, {"b": 100}))
    score(s, escalated)
    assert escalated.passed

    rolled_back = _obs(
        final_state="RESOLVED",
        action={"state": "APPLIED", "after_traffic": after},
        cloud=_cloud(1, [(150, 0)] * 3, {"a": 100}),
    )
    score(s, rolled_back)
    assert rolled_back.passed


def test_a_rerun_ignores_incidents_from_earlier_runs() -> None:
    from rr_sim.director.run import IncidentIndex

    index = IncidentIndex(api=None)  # type: ignore[arg-type]
    index.project_of = {"old": "sim-bad-config", "new": "sim-bad-config", "x": "sim-other"}
    index.summaries = {
        "old": {"opened_at": "2026-12-16T06:55:00Z"},
        "new": {"opened_at": "2026-12-16T07:42:00Z"},
        "x": {"opened_at": "2026-12-16T07:40:00Z"},
    }
    assert index.for_project("sim-bad-config") == ["old", "new"]
    assert index.for_project("sim-bad-config", frozenset({"old"})) == ["new"]
