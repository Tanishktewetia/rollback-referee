"""The rule baseline the agent has to beat, written the way an on-call engineer would.

    If the newest revision's 5xx rate is at least 5x the previous revision's, and the
    spike started within 15 minutes of a traffic shift, call it a revision regression
    and roll back. Otherwise escalate.

It reads the same computed ``Features`` the model sees, so any difference in results
comes from interpretation, not from different numbers. ``as_report`` turns the rule's
verdict into an ``InvestigationReport`` so it can also be run through the same policy
engine as the agent; that comparison isolates what the model adds.
"""

from __future__ import annotations

from dataclasses import dataclass

from rr_domain.features import Features
from rr_domain.ports import ModelError, ModelResult
from rr_domain.schemas import Cause, Confidence, Hypothesis, InvestigationReport, Outcome
from rr_worker.agent.adapters import ModelRequest
from rr_worker.evidence import Collected

RATIO = 5.0
SHIFT_WINDOW_MIN = 15.0


@dataclass(frozen=True)
class RuleVerdict:
    rollback: bool
    cause: Cause
    reason: str


def decide(f: Features) -> RuleVerdict:
    ratio = f.newest_vs_previous_ratio()
    since_shift = f.minutes_from_shift_to_first_bad
    if ratio is None:
        return RuleVerdict(False, Cause.UNKNOWN, "no error ratio between revisions")
    if ratio < RATIO:
        return RuleVerdict(False, Cause.UNKNOWN, f"ratio {ratio:.1f}x is under {RATIO:.0f}x")
    if since_shift is None or not 0 <= since_shift <= SHIFT_WINDOW_MIN:
        return RuleVerdict(False, Cause.UNKNOWN, "spike not within 15 min of a traffic shift")
    shown = "inf" if ratio == float("inf") else f"{ratio:.1f}"
    return RuleVerdict(
        True, Cause.REVISION_REGRESSION, f"{shown}x ratio, {since_shift:.0f} min after a shift"
    )


def as_report(verdict: RuleVerdict, c: Collected) -> InvestigationReport:
    """The verdict as a report citing the rule's own inputs, so it can run the same path.

    Statements carry no numbers, so the validator has nothing to reject; the rule's
    numbers are in the rows it cites.
    """
    f = c.features
    metrics = [
        i.id
        for i in c.items
        if i.kind == "revision_metrics"
        and i.observations.get("window") == "incident"
        and i.revision in (f.newest_revision, f.previous_revision)
    ]
    timing = c.ids_of_kind("deploy_timing")
    regression = Hypothesis(
        cause=Cause.REVISION_REGRESSION,
        statement="Rule: the newest revision fails far more than the previous one, "
        "soon after a traffic shift.",
        supporting_evidence_ids=[*metrics, *timing],
        confidence=Confidence.MEDIUM if verdict.rollback else Confidence.LOW,
    )
    other = Hypothesis(
        cause=Cause.UNKNOWN,
        statement="Rule: anything else; the rule has no way to tell other causes apart.",
        supporting_evidence_ids=metrics,
        confidence=Confidence.LOW,
    )
    if verdict.rollback:
        return InvestigationReport(
            outcome=Outcome.LIKELY_CAUSE,
            hypotheses=[regression, other],
            recommended_next_step="Roll back to the previous revision.",
            suspect_revision=f.newest_revision,
        )
    return InvestigationReport(
        outcome=Outcome.INSUFFICIENT_EVIDENCE,
        hypotheses=[other, regression],
        missing_information=[f"rule did not fire: {verdict.reason}"],
        recommended_next_step="Escalate to the on-call engineer.",
        suspect_revision=None,
    )


class RuleModel:
    """The rule baseline behind the model port: precomputed reports, one per fixture."""

    model_id = "rules-v1"

    def __init__(self, reports: dict[str, InvestigationReport]):
        self.reports = reports

    async def run(self, request: ModelRequest) -> ModelResult:
        if request.fixture not in self.reports:
            raise ModelError(f"no rule verdict for {request.fixture!r}")
        text = self.reports[request.fixture].model_dump_json()
        return ModelResult(text=text, model_id=self.model_id)
