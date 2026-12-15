"""The deterministic report used when the model is down or its output fails validation.

It reads only the computed features, cites rows by ID, and quotes numbers exactly as
they are stored, so it always passes the same validation as a model report. It is
deliberately conservative: any missing telemetry means ``insufficient_evidence``.
"""

from __future__ import annotations

from rr_domain.schemas import (
    Cause,
    Confidence,
    Hypothesis,
    InvestigationReport,
    Outcome,
)
from rr_worker.evidence import Collected

REGRESSION_RATIO = 5.0
PREVIOUS_MAX_RATE = 0.01


def _metric_id(c: Collected, revision: str | None, window: str) -> str | None:
    for item in c.items:
        if (
            item.kind == "revision_metrics"
            and item.revision == revision
            and item.observations.get("window") == window
        ):
            return item.id
    return None


def _pct(c: Collected, revision: str | None) -> float | None:
    s = c.features.stat(revision, "incident")
    if s is None or s.error_rate is None:
        return None
    return round(s.error_rate * 100, 2)


def fallback_report(c: Collected) -> InvestigationReport:
    f = c.features
    cross = c.ids_of_kind("cross_revision_errors")
    timing = c.ids_of_kind("deploy_timing")
    gaps = [
        i for i in c.items if i.kind == "telemetry_gap" and "runbook" not in str(i.observations)
    ]
    groups = c.ids_of_kind("error_group")
    new, old = f.newest_revision, f.previous_revision
    new_id, old_id = _metric_id(c, new, "incident"), _metric_id(c, old, "incident")
    missing = [str(g.observations["problem"]) for g in gaps]
    if old is not None and f.requests(old, "incident") < 50:
        missing.append(
            f"previous revision {old} served {f.requests(old, 'incident')} requests "
            "in the incident window (need 50)"
        )

    if gaps:
        return InvestigationReport(
            outcome=Outcome.INSUFFICIENT_EVIDENCE,
            hypotheses=[
                Hypothesis(
                    cause=Cause.UNKNOWN,
                    statement="Telemetry is incomplete, so the cause can't be determined.",
                    supporting_evidence_ids=[g.id for g in gaps],
                    confidence=Confidence.LOW,
                ),
                Hypothesis(
                    cause=Cause.REVISION_REGRESSION,
                    statement="A revision regression can't be ruled in or out without it.",
                    supporting_evidence_ids=timing,
                    confidence=Confidence.LOW,
                ),
            ],
            missing_information=missing,
            recommended_next_step="Restore the missing telemetry, then rerun the investigation.",
            suspect_revision=None,
        )

    regression = Hypothesis(
        cause=Cause.CONFIG_CHANGE if f.env_changed_same_image else Cause.REVISION_REGRESSION,
        statement=(
            f"{new} fails at {_pct(c, new)}% while {old} fails at {_pct(c, old)}% "
            "in the same window."
            if new_id and old_id
            else f"{new} received traffic shortly before the errors began."
        ),
        supporting_evidence_ids=[x for x in (new_id, old_id, *timing) if x],
        contradicting_evidence_ids=[],
        confidence=Confidence.MEDIUM,
    )
    shared = Hypothesis(
        cause=Cause.SHARED_DEPENDENCY,
        statement="Errors rise on every serving revision, which points at a shared dependency.",
        supporting_evidence_ids=[*cross, *groups[:2]],
        contradicting_evidence_ids=[],
        confidence=Confidence.MEDIUM,
    )

    if f.spike_on_all_revisions:
        regression.contradicting_evidence_ids = cross
        regression.confidence = Confidence.LOW
        return InvestigationReport(
            outcome=Outcome.LIKELY_CAUSE,
            hypotheses=[shared, regression],
            missing_information=missing,
            recommended_next_step=(
                "Escalate to the owner of the shared dependency; do not roll back."
            ),
            suspect_revision=None,
        )

    ratio = f.newest_vs_previous_ratio()
    old_rate = f.rate(old, "incident")
    if (
        ratio is not None
        and ratio >= REGRESSION_RATIO
        and old_rate is not None
        and old_rate < PREVIOUS_MAX_RATE
    ):
        shared.contradicting_evidence_ids = cross
        shared.statement = "A shared dependency would also fail the previous revision; it does not."
        shared.supporting_evidence_ids = []
        shared.confidence = Confidence.LOW
        return InvestigationReport(
            outcome=Outcome.LIKELY_CAUSE,
            hypotheses=[regression, shared],
            missing_information=missing,
            recommended_next_step=f"Consider shifting traffic from {new} back to {old}.",
            suspect_revision=new,
        )

    return InvestigationReport(
        outcome=Outcome.INSUFFICIENT_EVIDENCE,
        hypotheses=[
            regression.model_copy(update={"confidence": Confidence.LOW}),
            shared.model_copy(update={"confidence": Confidence.LOW}),
        ],
        missing_information=missing or ["no revision-specific signal strong enough to decide"],
        recommended_next_step="Escalate to the service owner with this evidence.",
        suspect_revision=None,
    )
