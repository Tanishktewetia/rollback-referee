"""Markdown export of an incident: what an engineer pastes into a postmortem."""

from __future__ import annotations

from typing import Any


def _ids(ids: list[str]) -> str:
    return ", ".join(f"`{i}`" for i in ids) or "none"


def render_markdown(d: dict[str, Any]) -> str:
    inc, svc = d["incident"], d["service"]
    lines = [
        f"# Incident {inc['id']}",
        "",
        f"- Service: {svc['name']} ({svc['env']}, {svc['project']}/{svc['region']})",
        f"- Symptom: {inc['symptom']}",
        f"- State: {inc['state']}",
        f"- Opened: {inc['opened_at']}",
    ]
    if inc.get("escalation_reason"):
        lines.append(f"- Escalation reason: {inc['escalation_reason']}")
    inv = d.get("investigation")
    if inv and inv.get("report"):
        r = inv["report"]
        lines += [
            "",
            "## Diagnosis",
            "",
            f"Outcome: **{r['outcome']}** (report from {inv['report_source']}, "
            f"model {inv['model_id']}, prompt {inv['prompt_version']}, "
            f"attempt {inv['attempt']}, cutoff {inv['cutoff_at']})",
            "",
        ]
        if r.get("suspect_revision"):
            lines.append(f"Suspect revision: `{r['suspect_revision']}`\n")
        for n, h in enumerate(r.get("hypotheses", []), 1):
            lines += [
                f"{n}. **{h['cause']}** ({h['confidence']}): {h['statement']}",
                f"   - Supports: {_ids(h.get('supporting_evidence_ids', []))}",
                f"   - Contradicts: {_ids(h.get('contradicting_evidence_ids', []))}",
            ]
        missing = r.get("missing_information") or []
        if missing:
            lines += ["", "Missing information:", *[f"- {m}" for m in missing]]
        if r.get("recommended_next_step"):
            lines += ["", f"Recommended next step: {r['recommended_next_step']}"]
        policy = inv.get("policy") or {}
        lines += ["", "## Policy", "", f"Result: **{policy.get('outcome') or 'not evaluated'}**"]
        lines += [f"- {reason}" for reason in policy.get("reasons", [])]
    a = d.get("action")
    if a:
        lines += [
            "",
            "## Action",
            "",
            f"- Change: {a['change']}",
            f"- State: {a['state']}",
            f"- Proposal hash: `{a['proposal_hash']}`",
            f"- Expires: {a['expires_at']}",
        ]
        if a.get("decision"):
            dec = a["decision"]
            lines.append(
                f"- Decision: {dec['decision']} by {dec['actor']} at {dec['decided_at']}"
                + (f" ({dec['reason']})" if dec.get("reason") else "")
            )
        if a.get("applied_at"):
            lines.append(f"- Applied: {a['applied_at']}")
        if a.get("error"):
            lines.append(f"- Error: {a['error']}")
    runs = d.get("verification") or []
    if runs:
        lines += ["", "## Verification", ""]
        for r in runs:
            lines.append(f"- {r['started_at']}: **{r['outcome']}**")
            lines += [f"  - {reason}" for reason in r.get("reasons", [])]
    return "\n".join(lines) + "\n"
