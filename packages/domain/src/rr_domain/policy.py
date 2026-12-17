"""Deterministic policy engine: the only code that can make a rollback eligible.

``evaluate`` is a pure function of the report, the features computed in code, the service
registration, the revision history read at investigation time, probe results, the runbook
and whether another action is in flight. Every gate is evaluated, so the operator sees
every reason a rollback is blocked, not just the first. The reasons are shown word for
word on the incident page, and each gate also records what it measured (``checks``) so
the decision trace shows the numbers the policy saw, not numbers rebuilt later.

Thresholds live in a versioned ``PolicyConfig``; the version is stored on every action.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from rr_domain.features import Features
from rr_domain.schemas import (
    Cause,
    InvestigationReport,
    Outcome,
    ProbeResult,
    RevisionHistory,
    RevisionInfo,
    Runbook,
)

COMPATIBLE_LABEL = "rollback-compatible"
MIGRATION_LABEL = "migration-blocks-rollback"


@dataclass(frozen=True)
class PolicyConfig:
    version: str = "v1"
    env: str = "staging"
    # Cloud Run env vars and secret refs belong to the revision, so rolling traffic back
    # undoes a bad config change just like a bad image.
    eligible_causes: tuple[Cause, ...] = (Cause.REVISION_REGRESSION, Cause.CONFIG_CHANGE)
    min_ratio: float = 5.0
    max_previous_rate: float = 0.01
    min_target_requests: int = 50
    # A suspect's error rate means nothing on a handful of requests: one client abort is
    # a 100% error rate. Same floor as the target's and as features.LOW_SAMPLE_REQUESTS.
    min_suspect_requests: int = 50
    min_target_probe_streak: int = 5
    probe_lookback: timedelta = timedelta(minutes=15)
    proposal_ttl: timedelta = timedelta(minutes=10)


POLICIES: dict[str, PolicyConfig] = {"v1": PolicyConfig()}


def policy_for(version: str) -> PolicyConfig:
    return POLICIES.get(version, POLICIES["v1"])


@dataclass(frozen=True)
class ServiceView:
    registered: bool
    env: str
    rollback_enabled: bool


@dataclass(frozen=True)
class PolicyInput:
    report: InvestigationReport
    features: Features
    service: ServiceView
    history: RevisionHistory | None
    probes: list[ProbeResult]
    runbook: Runbook | None
    evidence_kinds: dict[str, str]  # evidence ID -> kind
    action_in_flight: bool
    now: datetime


@dataclass(frozen=True)
class Fact:
    """One measurement a gate looked at: what it saw, and what it needed (if a threshold)."""

    label: str
    observed: str
    required: str | None = None

    def to_json(self) -> dict[str, str | None]:
        return {"label": self.label, "observed": self.observed, "required": self.required}


@dataclass(frozen=True)
class GateCheck:
    gate: str
    ok: bool
    facts: list[Fact]
    problems: list[str]

    def to_json(self) -> dict[str, object]:
        return {
            "gate": self.gate,
            "ok": self.ok,
            "facts": [f.to_json() for f in self.facts],
            "problems": self.problems,
        }


@dataclass(frozen=True)
class PolicyResult:
    outcome: Literal["eligible", "blocked"]
    reasons: list[str]
    policy_version: str
    suspect_revision: str | None = None
    target_revision: str | None = None
    passed: list[str] = field(default_factory=list)
    checks: list[GateCheck] = field(default_factory=list)

    @property
    def eligible(self) -> bool:
        return self.outcome == "eligible"


def _pct(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate * 100:.2f}%"


def _ratio(ratio: float | None) -> str:
    # Strings, never a float: an infinite ratio (previous revision had no errors) would
    # otherwise reach JSONB as Infinity, which Postgres rejects.
    if ratio is None:
        return "n/a"
    return "no errors before" if ratio == float("inf") else f"{ratio:.1f}x"


def probe_streak(probes: list[ProbeResult], revision: str, since: datetime) -> int:
    """Consecutive passing probes for ``revision``, counted back from the latest one."""
    mine = sorted(
        (p for p in probes if p.revision == revision and p.at >= since), key=lambda p: p.at
    )
    streak = 0
    for p in reversed(mine):
        if not p.passed:
            break
        streak += 1
    return streak


def _find(history: RevisionHistory | None, name: str | None) -> RevisionInfo | None:
    if history is None or name is None:
        return None
    return next((r for r in history.revisions if r.name == name), None)


def evaluate(inp: PolicyInput, config: PolicyConfig | None = None) -> PolicyResult:
    cfg = config or POLICIES["v1"]
    reasons: list[str] = []
    passed: list[str] = []
    checks: list[GateCheck] = []
    f, report = inp.features, inp.report

    def gate(name: str, problems: list[str], facts: list[Fact] | None = None) -> None:
        if problems:
            reasons.extend(problems)
        else:
            passed.append(name)
        checks.append(GateCheck(name, not problems, facts or [], problems))

    # 1. Scope
    scope: list[str] = []
    if not inp.service.registered:
        scope.append("Blocked: service is not registered")
    if inp.service.env != cfg.env:
        scope.append(f"Blocked: service env is {inp.service.env} (rollbacks only in {cfg.env})")
    if not inp.service.rollback_enabled:
        scope.append("Blocked: rollback is not enabled for this service")
    gate(
        "scope",
        scope,
        [
            Fact("Registered", "yes" if inp.service.registered else "no", "yes"),
            Fact("Environment", inp.service.env, cfg.env),
            Fact("Rollback enabled", "yes" if inp.service.rollback_enabled else "no", "yes"),
        ],
    )

    # 2. Telemetry: never act on a partial picture.
    telemetry: list[str] = []
    for failure in f.telemetry_failures:
        telemetry.append(f"Blocked: telemetry read failed ({failure})")
    if f.data_gaps:
        telemetry.append(f"Blocked: metric points missing ({len(f.data_gaps)} gaps)")
    gate(
        "telemetry",
        telemetry,
        [
            Fact("Failed reads", str(len(f.telemetry_failures)), "0"),
            Fact("Missing metric points", str(len(f.data_gaps)), "0"),
        ],
    )

    # 3. Diagnosis
    diagnosis: list[str] = []
    top = report.top()
    if report.outcome != Outcome.LIKELY_CAUSE:
        diagnosis.append(f"Blocked: investigation outcome is {report.outcome.value}")
    if top is None:
        diagnosis.append("Blocked: report has no hypotheses")
    else:
        if top.cause not in cfg.eligible_causes:
            diagnosis.append(f"Blocked: top hypothesis is {top.cause.value}, not a bad revision")
        if not top.supporting_evidence_ids:
            diagnosis.append("Blocked: top hypothesis cites no supporting evidence")
        contra = [
            e
            for e in top.contradicting_evidence_ids
            if inp.evidence_kinds.get(e) == "cross_revision_errors"
        ]
        if contra:
            diagnosis.append(
                f"Blocked: errors on other revisions contradict the diagnosis ({', '.join(contra)})"
            )
    suspect = report.suspect_revision
    if suspect is None:
        diagnosis.append("Blocked: report names no suspect revision")
    elif suspect != f.newest_revision:
        diagnosis.append(
            f"Blocked: suspect {suspect} is not the newest serving revision "
            f"({f.newest_revision or 'unknown'})"
        )
    gate(
        "diagnosis",
        diagnosis,
        [
            Fact("Investigation outcome", report.outcome.value, Outcome.LIKELY_CAUSE.value),
            Fact(
                "Top hypothesis",
                top.cause.value if top else "none",
                " or ".join(c.value for c in cfg.eligible_causes),
            ),
            Fact("Evidence cited", str(len(top.supporting_evidence_ids)) if top else "0", "1+"),
            Fact("Suspect revision", suspect or "none", f.newest_revision or "unknown"),
        ],
    )

    # 4. Revision-specific signal
    signal: list[str] = []
    signal_facts: list[Fact] = []
    target = f.previous_revision
    if f.spike_on_all_revisions:
        signal.append(
            "Blocked: errors rose on every serving revision "
            f"({', '.join(f.shared_spike_revisions)})"
        )
    suspect_served = f.requests(f.newest_revision, "incident") if f.newest_revision else 0
    signal_facts.append(
        Fact("Errors on every revision", "yes" if f.spike_on_all_revisions else "no", "no")
    )
    signal_facts.append(
        Fact("Suspect requests", str(suspect_served), f"{cfg.min_suspect_requests}+")
    )
    if f.newest_revision and suspect_served < cfg.min_suspect_requests:
        signal.append(
            f"Blocked: suspect {f.newest_revision} served {suspect_served} requests in the "
            f"incident window (need {cfg.min_suspect_requests})"
        )
    if target is None:
        signal.append("Blocked: no previous revision to compare with")
    else:
        new_rate = f.rate(f.newest_revision, "incident")
        old_rate = f.rate(target, "incident")
        ratio = f.newest_vs_previous_ratio()
        signal_facts += [
            Fact("Suspect error rate", _pct(new_rate)),
            Fact("Previous error rate", _pct(old_rate), f"under {_pct(cfg.max_previous_rate)}"),
            Fact("Suspect vs previous", _ratio(ratio), f"{cfg.min_ratio:g}x+"),
        ]
        if old_rate is None:
            signal.append(
                f"Blocked: previous revision {target} served no requests in the incident window"
            )
        else:
            if old_rate >= cfg.max_previous_rate:
                signal.append(
                    f"Blocked: previous revision error rate is {_pct(old_rate)} "
                    f"(need under {_pct(cfg.max_previous_rate)})"
                )
            if ratio is None or ratio < cfg.min_ratio:
                signal.append(
                    f"Blocked: suspect error rate {_pct(new_rate)} is not {cfg.min_ratio:g}x "
                    f"the previous revision's {_pct(old_rate)}"
                )
    gate("revision_signal", signal, signal_facts)

    # 5. Target health
    health: list[str] = []
    health_facts: list[Fact] = []
    target_info = _find(inp.history, target)
    if target is not None:
        if target_info is None:
            health.append(f"Blocked: target revision {target} not found in the revision history")
        served = f.requests(target, "incident")
        streak = probe_streak(inp.probes, target, inp.now - cfg.probe_lookback)
        health_facts += [
            Fact("Target revision", target),
            # Either one is enough, so each threshold names the other.
            Fact("Target requests", str(served), f"{cfg.min_target_requests}+ or the streak"),
            Fact(
                "Target probe streak",
                str(streak),
                f"{cfg.min_target_probe_streak}+ or the requests",
            ),
        ]
        if served < cfg.min_target_requests and streak < cfg.min_target_probe_streak:
            health.append(
                f"Blocked: previous revision served {served} requests "
                f"(need {cfg.min_target_requests}) and passed {streak} probes in a row "
                f"(need {cfg.min_target_probe_streak})"
            )
    gate("target_health", health, health_facts)

    # 6. Compatibility
    compat: list[str] = []
    compat_facts: list[Fact] = []
    if target_info is not None:
        compat_facts.append(
            Fact(COMPATIBLE_LABEL, target_info.labels.get(COMPATIBLE_LABEL, "missing"), "true")
        )
        if target_info.labels.get(COMPATIBLE_LABEL) != "true":
            compat.append(f"Blocked: {target} is not labelled {COMPATIBLE_LABEL}=true")
        # Either revision can carry the marker. Only absence or explicit
        # "false" is safe. A malformed value requires an operator review.
        for revision in (target_info, _find(inp.history, f.newest_revision)):
            if revision is not None and revision.labels.get(MIGRATION_LABEL, "false") != "false":
                compat.append(
                    f"Blocked: a migration blocks rolling back to {target} "
                    f"({MIGRATION_LABEL} on {revision.name})"
                )
    if target_info is not None:
        markers = [
            r.name
            for r in (target_info, _find(inp.history, f.newest_revision))
            if r is not None and r.labels.get(MIGRATION_LABEL, "false") != "false"
        ]
        compat_facts.append(Fact(MIGRATION_LABEL, ", ".join(markers) or "none", "none"))
    gate("compatibility", compat, compat_facts)

    # 7. Runbook
    if inp.runbook is None or not inp.runbook.version:
        gate(
            "runbook",
            ["Blocked: no runbook for this service and symptom"],
            [Fact("Runbook", "none", "present")],
        )
    else:
        gate("runbook", [], [Fact("Runbook", f"{inp.runbook.id} @ {inp.runbook.version[:12]}")])

    # 8. No concurrent change
    gate(
        "no_concurrent_change",
        ["Blocked: another action for this service is approved or in flight"]
        if inp.action_in_flight
        else [],
        [Fact("Other action in flight", "yes" if inp.action_in_flight else "no", "no")],
    )

    return PolicyResult(
        outcome="blocked" if reasons else "eligible",
        reasons=reasons,
        policy_version=cfg.version,
        suspect_revision=suspect,
        target_revision=target,
        passed=passed,
        checks=checks,
    )
