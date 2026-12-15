"""Run the model once, allow one repair, and fall back to the deterministic report.

The model can recommend; it can never make an action eligible (that's the policy
engine). It also can't make the investigation fail: if the model is down, times out, or
returns something that doesn't validate twice, the fallback report is used and the
investigation records why.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from rr_domain.ports import ModelError, ModelUsage
from rr_domain.schemas import InvestigationReport
from rr_worker.agent.adapters import InvestigatorModel, ModelRequest
from rr_worker.agent.fallback import fallback_report
from rr_worker.agent.hardness import hard_reasons
from rr_worker.agent.tools import ToolBox
from rr_worker.agent.validate import validate_report
from rr_worker.evidence import Collected, compact_bundle


@dataclass
class AgentOutcome:
    report: InvestigationReport
    source: str  # model | model_repaired | fallback
    model_id: str
    usage: ModelUsage
    tool_calls: list[dict[str, Any]]
    validation_errors: list[str] = field(default_factory=list)
    unsupported_claims_before_validation: int = 0
    model_error: str | None = None
    latency_ms: int = 0
    raw_outputs: list[str] = field(default_factory=list)


def build_user_message(collected: Collected) -> str:
    return (
        "Investigate this alert. Evidence bundle (JSON):\n"
        + json.dumps(compact_bundle(collected), indent=1, sort_keys=False)
        + "\n\nUse tools only if you need per-minute detail or full rows."
    )


def _add(a: ModelUsage, b: ModelUsage) -> ModelUsage:
    return ModelUsage(
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        cost_usd=round(a.cost_usd + b.cost_usd, 6),
    )


async def run_agent(
    model: InvestigatorModel, system_prompt: str, collected: Collected, fixture: str | None
) -> AgentOutcome:
    started = time.monotonic()
    tools = ToolBox(collected)
    user = build_user_message(collected)
    usage = ModelUsage()
    errors: list[str] = []
    raw: list[str] = []
    model_id = model.model_id

    def done(report: InvestigationReport, source: str, **kw: Any) -> AgentOutcome:
        return AgentOutcome(
            report=report,
            source=source,
            model_id=model_id,
            usage=usage,
            tool_calls=tools.calls,
            validation_errors=errors,
            latency_ms=int((time.monotonic() - started) * 1000),
            raw_outputs=raw,
            **kw,
        )

    hard = bool(hard_reasons(collected.features))
    try:
        first = await model.run(ModelRequest(system_prompt, user, tools, fixture, hard=hard))
    except ModelError as exc:
        return done(fallback_report(collected), "fallback", model_error=str(exc))
    usage = _add(usage, first.usage)
    model_id = first.model_id
    raw.append(first.text)
    v1 = validate_report(first.text, collected)
    unsupported = v1.unsupported_claims
    if v1.ok and v1.report is not None:
        return done(v1.report, "model", unsupported_claims_before_validation=unsupported)

    errors.extend(v1.errors)
    try:
        second = await model.run(
            ModelRequest(
                system_prompt,
                user,
                tools,
                fixture,
                repair_feedback="\n".join(f"- {e}" for e in v1.errors),
                previous_output=first.text,
                hard=True,  # a failed report gets the stronger model
            )
        )
    except ModelError as exc:
        return done(
            fallback_report(collected),
            "fallback",
            model_error=str(exc),
            unsupported_claims_before_validation=unsupported,
        )
    usage = _add(usage, second.usage)
    if second.model_id != model_id:
        model_id = f"{model_id}+{second.model_id}"
    raw.append(second.text)
    v2 = validate_report(second.text, collected)
    if v2.ok and v2.report is not None:
        return done(v2.report, "model_repaired", unsupported_claims_before_validation=unsupported)
    errors.extend(f"after repair: {e}" for e in v2.errors)
    return done(
        fallback_report(collected),
        "fallback",
        model_error="report failed validation twice",
        unsupported_claims_before_validation=unsupported,
    )
