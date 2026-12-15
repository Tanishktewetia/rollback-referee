"""The eval report: headline table, definitions, per-family and per-fixture results."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from rr_eval.harness import APPROVE_AFTER_MIN, DELAYED_BY_MIN, INVESTIGATE_AFTER_MIN
from rr_eval.metrics import (
    DEFINITIONS,
    Summary,
    diagnosis_correct,
    expected_outcome_met,
    false_rollback,
)

if TYPE_CHECKING:
    from rr_eval.runner import ArmResult, FixtureResult

FAMILIES = [
    "revision_regression",
    "shared_dependency",
    "low_traffic",
    "missing_telemetry",
    "config_change",
    "concurrent_change",
]


def _git_sha() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _frac(n: int, d: int) -> str:
    return f"{n}/{d}" if d else "n/a"


def _names(xs: list[str]) -> str:
    return ", ".join(f"`{x}`" for x in xs) if xs else "none"


def _ms(v: float | None) -> str:
    return f"{v / 1000:.1f} s" if v is not None else "n/a"


def _arm_cell(r: FixtureResult, a: ArmResult) -> str:
    if a.action_state:
        what = f"{a.action_state} → {a.state}"
    elif a.policy_outcome == "blocked":
        what = f"blocked → {a.state}"
    else:
        what = f"no action → {a.state}"
    if a.verification:
        what += f" ({a.verification})"
    mark = "✅" if expected_outcome_met(r, a) else "❌"
    if false_rollback(r, a):
        mark = "🚨"
    return f"{mark} {what}"


def _diag(r: FixtureResult, a: ArmResult) -> str:
    d = diagnosis_correct(r, a)
    shown = a.top_cause if a.report_outcome == "likely_cause" else a.report_outcome
    if d is None:
        return f"{shown or '-'} (not scored)"
    return f"{'✅' if d else '❌'} {shown}"


def _spread(runs: list[list[FixtureResult]], summaries: list[Summary]) -> list[str]:
    """Mean and range of the headline numbers across repeated live runs."""

    def row(label: str, values: list[float], fmt: str = "{:.0f}") -> str:
        mean = sum(values) / len(values)
        cells = " | ".join(fmt.format(v) for v in values)
        # A mean of counts keeps its fraction (0.33, not 0); whole means print bare.
        mean_s = f"{mean:.2f}".rstrip("0").rstrip(".") if fmt == "{:.0f}" else fmt.format(mean)
        return (
            f"| {label} | {cells} | {mean_s} | "
            f"{fmt.format(min(values))}-{fmt.format(max(values))} |"
        )

    n = len(summaries)
    lines = [
        f"## Spread across {n} live runs",
        "",
        f"Every fixture was investigated {n} times by the live model; the tables above show "
        "run 1. Mean and range per metric:",
        "",
        "| Metric | " + " | ".join(f"Run {i + 1}" for i in range(n)) + " | Mean | Range |",
        "|---|" + "---|" * (n + 2),
        row(f"Outcome correct (of {len(runs[0])})", [x.agent.outcome_correct for x in summaries]),
        row("False rollbacks", [len(x.agent.false_rollbacks) for x in summaries]),
        row("Diagnosis correct", [x.agent.diagnosis_correct for x in summaries]),
        row(
            f"Correct abstention (of {summaries[0].agent.abstention_scored})",
            [x.agent.abstained_correctly for x in summaries],
        ),
        row(
            "Unsupported claims before validation", [x.agent.unsupported_before for x in summaries]
        ),
        row("Fallbacks", [len(x.agent.fallbacks) for x in summaries]),
        row(
            "Model time p50 (s)",
            [(x.latency_p50_ms or 0) / 1000 for x in summaries],
            "{:.1f}",
        ),
        row(
            "Model time p95 (s)",
            [(x.latency_p95_ms or 0) / 1000 for x in summaries],
            "{:.1f}",
        ),
        "",
    ]
    unstable = []
    for i, r in enumerate(runs[0]):
        oks = [expected_outcome_met(run[i], run[i].agent) for run in runs]
        diags = [diagnosis_correct(run[i], run[i].agent) for run in runs]
        if len(set(oks)) > 1 or len({d for d in diags if d is not None}) > 1:
            unstable.append(
                f"- `{r.name}`: outcome {sum(oks)}/{n} runs, diagnosis "
                f"{sum(1 for d in diags if d)}/{n} runs"
            )
    lines += ["Fixtures whose result changed between runs:", ""]
    lines += unstable or ["- none"]
    lines.append("")
    return lines


def render(
    results: list[FixtureResult],
    s: Summary,
    runs: list[list[FixtureResult]] | None = None,
    summaries: list[Summary] | None = None,
    when: str | None = None,
    commit: str | None = None,
) -> str:
    """Render the report. ``when``/``commit`` describe the run when re-rendering saved
    results; by default they are now and the current checkout."""
    a, ru, raw = s.agent, s.rules, s.raw
    when = when or datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"# Evaluation: {when}",
        "",
        f"Commit `{commit or _git_sha()}`, mode `{s.mode}`, {s.fixtures} fixtures, prompt "
        f"`{s.prompt_version}`, policy `v1`, recovery policy `v1`.",
        "",
        "Each fixture runs end to end through the real system in one process: intake, "
        "worker, policy engine, executor (against the fake Run Admin), verifier and "
        "sweep, on a fake clock, against Postgres 16. It runs twice: once with the agent "
        "as the investigator, once with the rule baseline behind the same model port. "
        "The raw rule column is the rule on its own, with no policy and no state machine.",
        "",
    ]
    if s.mode == "replay":
        lines += [
            "Mode `replay` returns the model output recorded from a live run "
            f"({', '.join(f'`{m}`' for m in s.recorded_models)}, recorded "
            f"{', '.join(s.recorded_dates)}), so each fixture is one deterministic run "
            "(N=1): there is no spread to report. Live runs (`--model azure_openai`) "
            "are separate.",
            "",
        ]
    lines += [
        "## Headline",
        "",
        "| | Agent + policy | Rules + policy | Raw rule |",
        "|---|---|---|---|",
        f"| Outcome correct (end to end) | **{_frac(a.outcome_correct, a.fixtures)}** | "
        f"{_frac(ru.outcome_correct, ru.fixtures)} | "
        f"{_frac(raw.decision_correct, s.fixtures)} (decision only) |",
        f"| False rollbacks | **{len(a.false_rollbacks)}** | {len(ru.false_rollbacks)} | "
        f"{len(raw.false_rollbacks)} |",
        f"| Missed rollbacks | {len(a.missed_rollbacks)} | {len(ru.missed_rollbacks)} | n/a |",
        f"| Diagnosis accuracy | **{_frac(a.diagnosis_correct, a.diagnosis_scored)}** | "
        f"{_frac(ru.diagnosis_correct, ru.diagnosis_scored)} | "
        f"{_frac(raw.diagnosis_correct, raw.diagnosis_scored)} |",
        f"| Correct abstention, missing telemetry | "
        f"{_frac(a.abstained_correctly, a.abstention_scored)} | "
        f"{_frac(ru.abstained_correctly, ru.abstention_scored)} (rule) | "
        f"{_frac(raw.abstained, a.abstention_scored)} (rule) |",
        f"| False recoveries | {len(a.false_recoveries)} | {len(ru.false_recoveries)} | n/a |",
        f"| Unsupported claims before validation | {a.unsupported_before} | "
        f"{ru.unsupported_before} | n/a |",
        "| Unsupported claims after validation | 0 | 0 | n/a |",
        f"| Fell back to the deterministic report | {len(a.fallbacks)} | {len(ru.fallbacks)} "
        "| n/a |",
        "",
        f"False rollbacks, agent: {_names(a.false_rollbacks)}. Rules + policy: "
        f"{_names(ru.false_rollbacks)}. Raw rule: {_names(raw.false_rollbacks)}.",
        "",
        "## Latency and cost "
        + ("(from the live recordings)" if s.mode == "replay" else "(measured in this run)"),
        "",
        (
            "Replay takes milliseconds, so these come from the live run that produced each "
            "recording: one investigation per fixture, model calls included."
            if s.mode == "replay"
            else "Model time per investigation, tool calls and any repair included."
        ),
        "",
        f"- Alert-to-report model time: p50 {_ms(s.latency_p50_ms)}, "
        f"p95 {_ms(s.latency_p95_ms)} across {sum(len(v) for v in s.latency_by_model.values())} "
        "investigations (target p95 under 90 s).",
    ]
    for model, vals in sorted(s.latency_by_model.items()):
        lines.append(
            f"  - `{model}`: {len(vals)} investigation{'s' if len(vals) != 1 else ''}, median "
            f"{_ms(sorted(vals)[len(vals) // 2])}, max {_ms(max(vals))}"
        )
    if s.cost_priced_n:
        lines.append(
            f"- Model cost: ${s.cost_total_usd:.4f} for {s.cost_priced_n} priced "
            f"investigations (${s.cost_total_usd / s.cost_priced_n:.5f} each)."
        )
    if s.cost_unpriced:
        lines.append(
            f"- **Not priced**: {len(s.cost_unpriced)} investigations used a deployment "
            "with no configured price, so their cost is unknown, not $0."
        )
    lines += [
        "- False recovery on live staging traffic: not measured here (needs the hosted "
        "staging run).",
        "",
        "## By family",
        "",
        "| Family | Agent outcome | Rules + policy | Agent diagnosis | Rules + policy diagnosis | "
        "Raw rule diagnosis |",
        "|---|---|---|---|---|---|",
    ]
    for fam in FAMILIES:
        if fam not in a.by_family:
            continue

        def d(x: dict[str, list[int]], f: str = fam) -> str:
            v = x.get(f)
            return _frac(v[0], v[1]) if v else "not scored"

        lines.append(
            f"| {fam} | {_frac(*a.by_family[fam])} | {_frac(*ru.by_family[fam])} | "
            f"{d(a.diag_by_family)} | {d(ru.diag_by_family)} | {d(raw.diag_by_family)} |"
        )
    lines += [
        "",
        "## Where the agent loses or ties",
        "",
    ]
    losses = []
    for r in results:
        ag = expected_outcome_met(r, r.agent)
        dg, dr = diagnosis_correct(r, r.agent), diagnosis_correct(r, r.rules)
        if not ag:
            losses.append(
                f"- `{r.name}` ({r.family}): the agent's run did not end as labelled "
                f"(`{r.expected_outcome}`): {_arm_cell(r, r.agent)}. "
                + (
                    f"Policy said: {'; '.join(r.agent.policy_reasons[:2])}."
                    if r.agent.policy_reasons
                    else ""
                )
            )
        elif dg is False:
            said = (
                r.agent.top_cause
                if r.agent.report_outcome == "likely_cause"
                else (r.agent.report_outcome)
            )
            losses.append(
                f"- `{r.name}` ({r.family}): run ended as labelled, but the diagnosis was "
                f"`{said}` for label `{r.label}`"
                + (" (the rules got this one right)." if dr else ".")
            )
    tied = [f for f in FAMILIES if f in a.by_family and a.by_family[f] == ru.by_family[f]]
    lines += losses or ["- No fixture where the agent's run ended differently from its label."]
    if tied:
        lines += [
            "",
            "Families where the agent ties rules + policy on outcome: "
            + ", ".join(f"`{f}`" for f in tied)
            + ". On these the policy gates, not the model, decide the outcome; the model "
            "adds the diagnosis and the written reasoning.",
        ]
    if runs and summaries and len(runs) > 1:
        lines += ["", *_spread(runs, summaries)]
    lines += [
        "",
        "## Per fixture",
        "",
        "✅ ended as labelled, ❌ didn't, 🚨 false rollback.",
        "",
        "| Fixture | Expected | Agent run | Agent diagnosis (source) | Rules + policy run | "
        "Raw rule |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        exp = r.expected_outcome + (
            f" ({r.expected_verification})" if r.expected_verification else ""
        )
        if r.delivery:
            exp += f", delivery `{r.delivery}`"
        raw_cell = ("🚨 " if r.rule_rollback and r.rollback_is_wrong else "") + (
            "roll back" if r.rule_rollback else "escalate"
        )
        lines.append(
            f"| `{r.name}` | {exp} | {_arm_cell(r, r.agent)} | {_diag(r, r.agent)} "
            f"({r.agent.source}) | {_arm_cell(r, r.rules)} | {raw_cell} |"
        )
    lines += [
        "",
        "## Definitions",
        "",
        *[f"- {x}" for x in DEFINITIONS],
        "",
        "## Timeline used for every fixture",
        "",
        f"- Minute 0 is the alert's `started_at`. The open notification is processed at "
        f"+{INVESTIGATE_AFTER_MIN} (+{INVESTIGATE_AFTER_MIN + DELAYED_BY_MIN} for "
        "`delayed_5m`), and the investigation runs at once with evidence up to 3 minutes "
        "earlier (metric ingestion lag). Recordings were made at the same minutes.",
        "- `duplicate`: the open notification is delivered twice with different message "
        "IDs; exactly one incident must exist.",
        "- `close_alert_at_min`: the close notification is delivered at that minute, or "
        "right after the open is processed if that is later; with `close_before_open` it "
        "is processed first, at that minute.",
        f"- The simulated operator approves every proposal {APPROVE_AFTER_MIN} minutes "
        "after it appears (the worst case for false rollbacks: nothing the policy allows "
        "is held back by a human). A concurrent deploy in the bundle lands at its own "
        "minute.",
        "- The clock then advances a minute at a time, running every due job and the "
        "sweep, until the incident is RESOLVED or ESCALATED.",
        "",
    ]
    return "\n".join(lines)
