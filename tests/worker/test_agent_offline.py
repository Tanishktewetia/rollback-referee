import json

import pytest

from rr_domain.ports import ModelError, ModelResult
from rr_domain.schemas import Cause, Outcome
from rr_worker.agent.adapters import ModelRequest, report_json_schema
from rr_worker.agent.agent import run_agent
from rr_worker.agent.fallback import fallback_report
from rr_worker.agent.tools import MAX_TOOL_CALLS, ToolBox
from rr_worker.agent.validate import validate_report
from tests.worker.helpers import collected_for


async def test_evidence_ids_are_unique_and_numbered() -> None:
    c = await collected_for("revision_regression_01")
    ids = [i.id for i in c.items]
    assert len(ids) == len(set(ids))
    assert "ev-cross_revision_errors-1" in ids
    assert "ev-runbook-1" in ids
    assert all(i.startswith("ev-") for i in ids)


@pytest.mark.parametrize(
    ("fixture", "cause", "suspect"),
    [
        ("revision_regression_01", Cause.REVISION_REGRESSION, "checkout-00042-vop"),
        ("shared_dependency_01", Cause.SHARED_DEPENDENCY, None),
    ],
)
async def test_fallback_report_is_valid_and_right(
    fixture: str, cause: Cause, suspect: str | None
) -> None:
    c = await collected_for(fixture)
    report = fallback_report(c)
    v = validate_report(report.model_dump_json(), c)
    assert v.ok, v.errors
    assert report.outcome is Outcome.LIKELY_CAUSE
    assert report.hypotheses[0].cause is cause
    assert report.suspect_revision == suspect


async def test_fallback_says_insufficient_when_telemetry_is_missing() -> None:
    from rr_telemetry.fixtures import FixtureTelemetry, load_bundle
    from rr_worker.evidence import collect
    from rr_worker.runbooks import FileRunbooks
    from tests.worker.helpers import SVC, T0

    bundle = load_bundle("fixtures", "revision_regression_01")
    bundle.spec.failures.error_groups = True
    from datetime import timedelta

    c = await collect(
        FixtureTelemetry(bundle, T0),
        FileRunbooks("runbooks"),
        SVC,
        t0=T0,
        cutoff=T0 + timedelta(minutes=2),
    )
    report = fallback_report(c)
    assert report.outcome is Outcome.INSUFFICIENT_EVIDENCE
    assert any("error_groups" in m for m in report.missing_information)
    assert validate_report(report.model_dump_json(), c).ok


def _report(statement: str, ids: list[str], suspect: str | None = None) -> str:
    return json.dumps(
        {
            "outcome": "likely_cause",
            "hypotheses": [
                {
                    "cause": "revision_regression",
                    "statement": statement,
                    "supporting_evidence_ids": ids,
                    "contradicting_evidence_ids": [],
                    "confidence": "high",
                },
                {
                    "cause": "shared_dependency",
                    "statement": "Less likely.",
                    "supporting_evidence_ids": [],
                    "contradicting_evidence_ids": ["ev-cross_revision_errors-1"],
                    "confidence": "low",
                },
            ],
            "suspect_revision": suspect,
        }
    )


async def test_validator_rejects_invented_ids_numbers_and_revisions() -> None:
    c = await collected_for("revision_regression_01")
    bad_id = validate_report(_report("Errors rose.", ["ev-made_up-9"]), c)
    assert not bad_id.ok and bad_id.unsupported_claims == 1

    bad_number = validate_report(
        _report("checkout-00042-vop fails at 37% of requests.", ["ev-deploy_timing-1"]), c
    )
    assert not bad_number.ok
    assert any("37" in e for e in bad_number.errors)

    bad_rev = validate_report(_report("Errors.", [], suspect="checkout-00099-xyz"), c)
    assert not bad_rev.ok

    not_json = validate_report("Sure! The cause is the new revision.", c)
    assert not not_json.ok and not_json.report is None


async def test_validator_accepts_numbers_from_cited_rows() -> None:
    c = await collected_for("revision_regression_01")
    row = next(
        i
        for i in c.items
        if i.kind == "revision_metrics"
        and i.revision == "checkout-00042-vop"
        and i.observations["window"] == "incident"
    )
    pct = row.observations["error_rate_pct"]
    v = validate_report(
        _report(f"checkout-00042-vop fails {pct}% of checkouts.", [row.id], "checkout-00042-vop"),
        c,
    )
    assert v.ok, v.errors


async def test_toolbox_enforces_budget_and_enums() -> None:
    c = await collected_for("revision_regression_01")
    box = ToolBox(c)
    bad = box.call("get_metric_window", {"metric": "cpu", "window": "incident"})
    assert "error" in bad
    ok = box.call(
        "get_metric_window",
        {"metric": "error_rate", "window": "incident", "revision": "checkout-00042-vop"},
    )
    assert ok["evidence_ids"]
    for _ in range(MAX_TOOL_CALLS):
        box.call("lookup_runbook", {"symptom": "5xx_spike"})
    assert "budget" in box.call("lookup_runbook", {"symptom": "5xx_spike"})["error"]


class _Scripted:
    model_id = "scripted"

    def __init__(self, outputs: list[str | Exception]):
        self.outputs = outputs
        self.requests: list[ModelRequest] = []

    async def run(self, request: ModelRequest) -> ModelResult:
        self.requests.append(request)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return ModelResult(text=out, model_id=self.model_id)


async def test_repair_then_accept() -> None:
    c = await collected_for("revision_regression_01")
    good = fallback_report(c).model_dump_json()
    model = _Scripted([_report("Made up 99 things.", ["ev-nope-1"]), good])
    out = await run_agent(model, "system", c, fixture=None)
    assert out.source == "model_repaired"
    assert out.unsupported_claims_before_validation >= 1
    assert model.requests[1].repair_feedback


async def test_two_bad_outputs_fall_back() -> None:
    c = await collected_for("shared_dependency_01")
    model = _Scripted(["nope", "still nope"])
    out = await run_agent(model, "system", c, fixture=None)
    assert out.source == "fallback"
    assert out.report.hypotheses[0].cause is Cause.SHARED_DEPENDENCY


async def test_model_down_falls_back() -> None:
    c = await collected_for("revision_regression_01")
    out = await run_agent(_Scripted([ModelError("503")]), "system", c, fixture=None)
    assert (out.source, out.model_error) == ("fallback", "503")


def test_response_schema_has_no_refs_and_no_eligibility() -> None:
    schema = json.dumps(report_json_schema())
    assert "$ref" not in schema
    assert "action_eligibility" not in schema
