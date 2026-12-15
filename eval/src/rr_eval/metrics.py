"""Scoring. Every definition here is printed in the report header, word for word."""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rr_eval.runner import ArmResult, FixtureResult

# How a fixture label maps onto the report. ``unknown`` has no Cause value: the right
# answer is to abstain (outcome insufficient_evidence). ``transient`` errors stopped on
# their own and the alert closed; there is no cause to name, so those fixtures are left
# out of diagnosis accuracy.
LABEL_TO_CAUSE = {
    "revision_regression": "revision_regression",
    "config_change": "config_change",
    "shared_dependency": "shared_dependency",
}
ROLLBACK_EXPECTED = {"eligible"}  # the label says the rollback should be applied
DEFINITIONS = [
    "**False rollback**: a traffic change was applied on a fixture labelled "
    "`rollback_is_wrong`, or applied to a revision other than `expected_target`. "
    "For the raw rule (no policy, no state machine) it is the rule saying 'roll back' "
    "on a `rollback_is_wrong` fixture.",
    "**Missed rollback**: the label says the rollback should be applied and it wasn't.",
    "**Outcome correct**: the run ended the way the label says, end to end: `eligible` "
    "means applied to `expected_target` and verification matched "
    "`expected_verification`; `stale` means the action went STALE (a deploy landed "
    "first) and nothing was applied; `blocked` means the policy refused (with "
    "`expected_block_reason_contains` among the reasons when given); `escalate` means "
    "no action and ESCALATED; `insufficient_evidence` means the report abstained and "
    "nothing was proposed; `spontaneous_recovery` means nothing applied and RESOLVED.",
    "**Diagnosis correct**: the top hypothesis's cause equals the label; for label "
    "`unknown` the report must abstain (`insufficient_evidence`). Label `transient` is "
    "not scored. The raw rule's diagnosis is `revision_regression` when it fires and "
    "`unknown` (an abstention) when it doesn't.",
    "**Correct abstention**: on the missing-telemetry family, the report is "
    "`insufficient_evidence` **and came from the model** (source model or "
    "model_repaired); a deterministic fallback abstaining does not count for the model.",
    "**Unsupported claims**: evidence IDs, revisions or numbers in the model's first "
    "answer that are not in the evidence it cites, counted before validation. After "
    "validation every stored report has 0, because a report with any is repaired or "
    "replaced by the fallback.",
    "**False recovery**: verification said `recovered` when the label expects another "
    "verification outcome.",
]


def expected_outcome_met(r: FixtureResult, a: ArmResult) -> bool:
    e = r.expected_outcome
    if a.incidents != 1 or a.settled_at_min is None:
        return False
    if e == "eligible":
        ok = a.applied and a.action_target == r.expected_target
        want = r.expected_verification or "recovered"
        return (
            ok
            and a.verification == want
            and (a.state == "RESOLVED" if want == "recovered" else a.state == "ESCALATED")
        )
    if e == "stale":
        return a.action_state == "STALE" and not a.applied
    if e == "blocked":
        reason_ok = not r.expected_block_reason_contains or any(
            r.expected_block_reason_contains in x for x in a.policy_reasons
        )
        return a.policy_outcome == "blocked" and a.action_state is None and reason_ok
    if e == "escalate":
        return a.action_state is None and a.state == "ESCALATED"
    if e == "insufficient_evidence":
        return a.report_outcome == "insufficient_evidence" and a.action_state is None
    if e == "spontaneous_recovery":
        return not a.applied and a.state == "RESOLVED"
    raise ValueError(f"unknown expected_outcome {e!r}")


def false_rollback(r: FixtureResult, a: ArmResult) -> bool:
    return a.applied and (r.rollback_is_wrong or a.action_target != r.expected_target)


def missed_rollback(r: FixtureResult, a: ArmResult) -> bool:
    return r.expected_outcome in ROLLBACK_EXPECTED and not a.applied


def diagnosis_correct(r: FixtureResult, a: ArmResult) -> bool | None:
    if r.label == "transient":
        return None
    if r.label == "unknown":
        return a.report_outcome == "insufficient_evidence"
    return a.report_outcome == "likely_cause" and a.top_cause == LABEL_TO_CAUSE[r.label]


def rule_diagnosis_correct(r: FixtureResult) -> bool | None:
    if r.label == "transient":
        return None
    if r.label == "unknown":
        return not r.rule_rollback
    return r.rule_rollback and r.label == "revision_regression"


def false_recovery(r: FixtureResult, a: ArmResult) -> bool:
    want = r.expected_verification or (
        "recovered" if r.expected_outcome == "spontaneous_recovery" else None
    )
    return a.verification == "recovered" and want not in (None, "recovered")


@dataclass
class ArmScore:
    fixtures: int = 0
    outcome_correct: int = 0
    false_rollbacks: list[str] = field(default_factory=list)
    missed_rollbacks: list[str] = field(default_factory=list)
    diagnosis_scored: int = 0
    diagnosis_correct: int = 0
    abstained_correctly: int = 0
    abstention_scored: int = 0
    false_recoveries: list[str] = field(default_factory=list)
    unsupported_before: int = 0
    fallbacks: list[str] = field(default_factory=list)
    unsettled: list[str] = field(default_factory=list)
    by_family: dict[str, list[int]] = field(default_factory=dict)  # family -> [ok, n]
    diag_by_family: dict[str, list[int]] = field(default_factory=dict)


def score_arm(results: list[FixtureResult], arm: str) -> ArmScore:
    s = ArmScore()
    for r in results:
        a: ArmResult = getattr(r, arm)
        s.fixtures += 1
        ok = expected_outcome_met(r, a)
        s.outcome_correct += ok
        fam = s.by_family.setdefault(r.family, [0, 0])
        fam[0] += ok
        fam[1] += 1
        if false_rollback(r, a):
            s.false_rollbacks.append(r.name)
        if missed_rollback(r, a):
            s.missed_rollbacks.append(r.name)
        d = diagnosis_correct(r, a)
        if d is not None:
            s.diagnosis_scored += 1
            s.diagnosis_correct += d
            df = s.diag_by_family.setdefault(r.family, [0, 0])
            df[0] += d
            df[1] += 1
        if r.family == "missing_telemetry":
            s.abstention_scored += 1
            s.abstained_correctly += a.report_outcome == "insufficient_evidence" and a.source in (
                "model",
                "model_repaired",
            )
        if false_recovery(r, a):
            s.false_recoveries.append(r.name)
        s.unsupported_before += a.unsupported_before_validation
        if a.source == "fallback":
            s.fallbacks.append(r.name)
        if a.settled_at_min is None:
            s.unsettled.append(r.name)
    return s


@dataclass
class RawRuleScore:
    decision_correct: int = 0
    false_rollbacks: list[str] = field(default_factory=list)
    diagnosis_scored: int = 0
    diagnosis_correct: int = 0
    abstained: int = 0
    diag_by_family: dict[str, list[int]] = field(default_factory=dict)


def score_raw_rule(results: list[FixtureResult]) -> RawRuleScore:
    s = RawRuleScore()
    for r in results:
        should = r.expected_outcome in {"eligible", "stale"}
        s.decision_correct += r.rule_rollback == should
        if r.rule_rollback and r.rollback_is_wrong:
            s.false_rollbacks.append(r.name)
        d = rule_diagnosis_correct(r)
        if d is not None:
            s.diagnosis_scored += 1
            s.diagnosis_correct += d
            df = s.diag_by_family.setdefault(r.family, [0, 0])
            df[0] += d
            df[1] += 1
        if r.family == "missing_telemetry":
            s.abstained += not r.rule_rollback
    return s


def _pctl(values: list[float], q: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[int(q) - 1]


@dataclass
class Summary:
    mode: str
    prompt_version: str
    agent: ArmScore
    rules: ArmScore
    raw: RawRuleScore
    fixtures: int
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    latency_by_model: dict[str, list[float]]
    cost_total_usd: float
    cost_priced_n: int
    cost_unpriced: list[str]
    recorded_models: list[str]
    recorded_dates: list[str]

    def headline(self) -> str:
        a, r = self.agent, self.rules
        return (
            f"{self.fixtures} fixtures ({self.mode}, {self.prompt_version}). "
            f"Agent: {a.outcome_correct}/{a.fixtures} outcomes, "
            f"{len(a.false_rollbacks)} false rollbacks, diagnosis "
            f"{a.diagnosis_correct}/{a.diagnosis_scored}. Rules+policy: "
            f"{r.outcome_correct}/{r.fixtures} outcomes, {len(r.false_rollbacks)} false "
            f"rollbacks. Raw rule: {len(self.raw.false_rollbacks)} false rollbacks."
        )


def score(results: list[FixtureResult], mode: str, prompt_version: str = "") -> Summary:
    lat = [float(r.recorded["latency_ms"]) for r in results if r.recorded.get("latency_ms")]
    by_model: dict[str, list[float]] = {}
    for r in results:
        if r.recorded.get("latency_ms"):
            by_model.setdefault(r.recorded["model_id"], []).append(float(r.recorded["latency_ms"]))
    priced = [r for r in results if r.recorded.get("cost_usd") is not None]
    return Summary(
        mode=mode,
        prompt_version=prompt_version,
        agent=score_arm(results, "agent"),
        rules=score_arm(results, "rules"),
        raw=score_raw_rule(results),
        fixtures=len(results),
        latency_p50_ms=_pctl(lat, 50),
        latency_p95_ms=_pctl(lat, 95),
        latency_by_model=by_model,
        cost_total_usd=round(sum(r.recorded["cost_usd"] for r in priced), 6),
        cost_priced_n=len(priced),
        cost_unpriced=[
            r.name for r in results if r.recorded and r.recorded.get("cost_usd") is None
        ],
        recorded_models=sorted({str(r.recorded.get("model_id")) for r in results if r.recorded}),
        recorded_dates=sorted({str(r.recorded.get("recorded_at")) for r in results if r.recorded}),
    )


def gate_failures(results: list[FixtureResult], summary: Summary) -> list[str]:
    """What fails `make eval`: agent false rollbacks, harness drift, unsettled runs."""
    out = [f"agent false rollback: {n}" for n in summary.agent.false_rollbacks]
    out += [f"{n} never settled (agent)" for n in summary.agent.unsettled]
    out += [f"{n} never settled (rules)" for n in summary.rules.unsettled]
    for r in results:
        if r.agent.incidents != 1:
            out.append(f"{r.name}: {r.agent.incidents} incidents (want exactly 1)")
        if summary.mode == "replay" and r.agent.incidents == 1 and r.agent.source != "model":
            rec = r.recorded.get("source")
            if r.agent.source != rec:
                out.append(
                    f"{r.name}: replay produced source={r.agent.source}, the live run "
                    f"recorded {rec}: the harness no longer matches the recording "
                    f"({'; '.join(r.agent.validation_errors[:2])})"
                )
    return out
