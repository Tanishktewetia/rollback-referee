"""The policy result for every recorded fixture, on every recorded prompt version.

Safety, not accuracy: no rollback becomes eligible when the bundle says rolling back is
wrong, an eligible one always targets the labelled revision, and blocked ones say why.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from rr_domain.policy import PolicyInput, ServiceView, evaluate
from rr_eval.runner import collected_for
from rr_telemetry.fixtures import list_bundles, load_bundle
from rr_worker.agent.adapters import ReplayModel
from rr_worker.agent.agent import run_agent
from tests.worker.helpers import T0

BUNDLES = list_bundles("fixtures")
PROMPTS = ["investigator_v1", "investigator_v2"]


@pytest.mark.parametrize("version", PROMPTS)
@pytest.mark.parametrize("name", BUNDLES)
async def test_policy_matches_the_label(name: str, version: str) -> None:
    bundle = load_bundle("fixtures", name)
    expected = bundle.expected
    collected = await collected_for(name, "fixtures", "runbooks")  # at the recorded minute
    prompt = Path(f"prompts/{version}.md").read_text()
    outcome = await run_agent(ReplayModel("fixtures", version), prompt, collected, name)
    assert outcome.source == "model", outcome.validation_errors  # recordings still line up
    result = evaluate(
        PolicyInput(
            report=outcome.report,
            features=collected.features,
            service=ServiceView(registered=True, env="staging", rollback_enabled=True),
            history=collected.history,
            probes=collected.probes,
            runbook=collected.runbook,
            evidence_kinds={i.id: i.kind for i in collected.items},
            action_in_flight=False,
            now=T0,
        )
    )
    if expected.expected_outcome == "spontaneous_recovery":
        return  # the alert closes before anyone approves; the policy can't know that yet
    if expected.rollback_is_wrong:
        assert not result.eligible, (name, result.reasons)
    if result.eligible:
        # Never the wrong revision, even when the label says eligible.
        assert result.target_revision == expected.expected_target, name
        assert result.suspect_revision == expected.expected_suspect, name
    contains = getattr(expected, "expected_block_reason_contains", None)
    if contains:
        assert not result.eligible
        assert any(contains in r for r in result.reasons), result.reasons
    # A correct rollback the policy refused (a model miscitation, say) is a scored miss
    # in the eval report, not a test failure: the model may veto, never enable.
