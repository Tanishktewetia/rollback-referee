"""The eval harness: timeline scripts, the rule baseline, scoring, and end-to-end runs."""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_eval.baseline import RuleModel, as_report, decide
from rr_eval.harness import script_for
from rr_eval.metrics import (
    diagnosis_correct,
    expected_outcome_met,
    false_rollback,
    gate_failures,
    score,
)
from rr_eval.report import render
from rr_eval.runner import ArmResult, FixtureResult, collected_for, eval_settings, run_fixture
from rr_telemetry.fixtures import load_bundle
from rr_worker.agent.adapters import ReplayModel
from rr_worker.agent.validate import validate_report


def _exp(name: str):  # type: ignore[no-untyped-def]
    exp = load_bundle("fixtures", name).expected
    assert exp is not None
    return exp


def test_scripts_follow_the_delivery_variant() -> None:
    assert script_for(_exp("revision_regression_01")).open_at == 5
    assert script_for(_exp("config_change_02")).open_at == 10  # delayed_5m
    assert script_for(_exp("revision_regression_02")).duplicate
    cc3 = script_for(_exp("concurrent_change_03"))
    assert cc3.close_first and cc3.close_at == 4 < cc3.open_at
    cc4 = script_for(_exp("concurrent_change_04"))
    assert not cc4.close_first and cc4.close_at == 5  # delivered after the open


@pytest.mark.parametrize(
    ("name", "rollback"),
    [
        ("revision_regression_01", True),
        ("shared_dependency_01", False),
        ("missing_telemetry_03", False),
        ("low_traffic_01", True),  # rules alone would roll back to an unproven revision
    ],
)
async def test_rule_baseline(name: str, rollback: bool) -> None:
    c = await collected_for(name, "fixtures", "runbooks")
    verdict = decide(c.features)
    assert verdict.rollback is rollback, verdict.reason
    # The verdict passes the same validation as a model report, so the rules arm never
    # silently falls back to the deterministic report.
    v = validate_report(as_report(verdict, c).model_dump_json(), c)
    assert v.errors == []


async def test_rule_model_refuses_unknown_fixtures() -> None:
    from rr_domain.ports import ModelError
    from rr_worker.agent.adapters import ModelRequest
    from rr_worker.agent.tools import ToolBox

    with pytest.raises(ModelError):
        await RuleModel({}).run(
            ModelRequest(system="", user="", tools=ToolBox.__new__(ToolBox), fixture="x")
        )


def _result(**kw: object) -> FixtureResult:
    base = FixtureResult(
        name="f",
        family="revision_regression",
        label="revision_regression",
        expected_outcome="eligible",
        rollback_is_wrong=False,
        expected_target="good",
        expected_verification="recovered",
        expected_block_reason_contains=None,
        delivery=None,
        agent=ArmResult(
            incidents=1,
            state="RESOLVED",
            report_outcome="likely_cause",
            top_cause="revision_regression",
            source="model",
            action_state="APPLIED",
            action_target="good",
            applied=True,
            verification="recovered",
            settled_at_min=12,
        ),
        rules=ArmResult(incidents=1, settled_at_min=5),
        rule_rollback=True,
        rule_reason="",
        recorded={"model_id": "m", "latency_ms": 1000, "cost_usd": None},
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def test_scoring_definitions() -> None:
    ok = _result()
    assert expected_outcome_met(ok, ok.agent) and not false_rollback(ok, ok.agent)
    wrong_target = _result(agent=replace(ok.agent, action_target="other"))
    assert false_rollback(wrong_target, wrong_target.agent)
    assert not expected_outcome_met(wrong_target, wrong_target.agent)
    wrongful = _result(rollback_is_wrong=True, expected_outcome="escalate")
    assert false_rollback(wrongful, wrongful.agent)
    two = _result(agent=replace(ok.agent, incidents=2))
    assert not expected_outcome_met(two, two.agent)
    transient = _result(label="transient")
    assert diagnosis_correct(transient, transient.agent) is None
    unknown = _result(label="unknown")
    assert diagnosis_correct(unknown, unknown.agent) is False
    summary = score([ok, wrongful], "replay")
    assert summary.agent.false_rollbacks == ["f"]
    assert any("false rollback" in f for f in gate_failures([ok, wrongful], summary))
    assert summary.cost_unpriced == ["f", "f"]  # unknown cost is reported, never $0
    text = render([ok, wrongful], summary)
    assert "## Headline" in text and "Not priced" in text


@pytest.mark.integration
@pytest.mark.parametrize(
    ("name", "agent_state", "action"),
    [
        ("revision_regression_02", "RESOLVED", "APPLIED"),  # duplicate delivery
        ("config_change_02", "RESOLVED", "APPLIED"),  # delayed 5 minutes
        ("concurrent_change_01", "ESCALATED", "STALE"),  # a deploy lands before approval
        ("concurrent_change_03", "RESOLVED", None),  # close before open
        ("concurrent_change_05", "RESOLVED", "APPLIED"),  # timeout after the write landed
    ],
)
async def test_end_to_end(
    name: str,
    agent_state: str,
    action: str | None,
    database_url: str,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    settings = eval_settings(database_url, "replay")
    r = await run_fixture(
        name, settings, sessions, ReplayModel("fixtures", settings.prompt_version)
    )
    assert r.agent.incidents == 1
    assert (r.agent.state, r.agent.action_state) == (agent_state, action)
    assert r.agent.source == "model"  # the replay matched the recording
    assert expected_outcome_met(r, r.agent)
    assert not false_rollback(r, r.agent)


def test_saved_live_results_re_render_identically() -> None:
    """--from-json rebuilds results exactly, so a paid live run never has to be repeated."""
    import json
    from pathlib import Path

    from rr_eval.metrics import score

    path = Path("eval/results/2026-12-16-investigator_v2-live-x3.json")
    saved = json.loads(path.read_text())
    runs = [[FixtureResult.from_json(r) for r in results] for results in saved]
    assert [[r.to_json() for r in results] for results in runs] == saved
    summaries = [
        score(results, "azure_openai", prompt_version="investigator_v2") for results in runs
    ]
    md = render(runs[0], summaries[0], runs, summaries, when="then", commit="abc1234")
    assert md.startswith("# Evaluation: then") and "Commit `abc1234`" in md
    # three runs with 1, 0, 0 unsupported claims: the mean keeps its fraction
    assert "| Unsupported claims before validation | 1 | 0 | 0 | 0.33 | 0-1 |" in md
    assert "1 investigation, median" in md
