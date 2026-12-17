"""Where the incident goes after its investigation.

The policy engine runs on every completed report and its result is stored on the
investigation. Then:

- The alert already closed: VERIFYING. A stopped alert is a signal to check, never a pass.
- The policy says eligible: one PROPOSED action with the traffic change, the etag read
  at investigation time and a 10-minute expiry; the incident waits for a human.
- Otherwise: ESCALATED, with the policy's reasons as the escalation reason.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from rr_common.settings import Settings
from rr_db import jobs
from rr_db.models import Action, Incident, Investigation, Service
from rr_db.repositories import audit, transition_incident
from rr_domain.policy import PolicyInput, PolicyResult, ServiceView, evaluate, policy_for
from rr_domain.proposal import build_proposal, describe_change
from rr_domain.schemas import InvestigationReport
from rr_domain.states import LOCKING_ACTION_STATES, ActionState, IncidentState
from rr_worker.evidence import Collected


def verify_dedup_key(incident_id: uuid.UUID, tag: str) -> str:
    return f"verify:{incident_id}:{tag}"


def expire_dedup_key(action_id: uuid.UUID) -> str:
    return f"expire:{action_id}"


def service_resource(service: Service) -> str:
    return f"projects/{service.project}/locations/{service.region}/services/{service.name}"


async def action_in_flight(s: AsyncSession, service_id: uuid.UUID) -> bool:
    q = select(
        exists().where(
            Action.service_id == service_id,
            Action.state.in_([st.value for st in LOCKING_ACTION_STATES]),
        )
    )
    return bool((await s.execute(q)).scalar())


async def run_policy(
    s: AsyncSession,
    service: Service,
    report: InvestigationReport,
    collected: Collected,
    now: datetime,
) -> PolicyResult:
    return evaluate(
        PolicyInput(
            report=report,
            features=collected.features,
            service=ServiceView(
                registered=True, env=service.env, rollback_enabled=service.rollback_enabled
            ),
            history=collected.history,
            probes=collected.probes,
            runbook=collected.runbook,
            evidence_kinds={i.id: i.kind for i in collected.items},
            action_in_flight=await action_in_flight(s, service.id),
            now=now,
        ),
        policy_for(service.policy_version),
    )


async def route_after_investigation(
    s: AsyncSession,
    incident_id: uuid.UUID,
    inv: Investigation,
    collected: Collected,
    settings: Settings,
    now: datetime,
) -> None:
    incident = await s.get(Incident, incident_id, with_for_update=True)
    assert incident is not None
    service = await s.get(Service, incident.service_id)
    assert service is not None
    report = InvestigationReport.model_validate(inv.report)

    result = await run_policy(s, service, report, collected, now)
    inv.policy_outcome = result.outcome
    inv.policy_reasons = result.reasons
    await audit(
        s,
        incident_id=incident_id,
        actor="policy",
        event_type="policy_evaluated",
        now=now,
        details={
            "investigation_id": str(inv.id),
            "outcome": result.outcome,
            "reasons": result.reasons,
            "passed": result.passed,
            "checks": [c.to_json() for c in result.checks],
            "policy_version": result.policy_version,
        },
    )

    if incident.closed_signal_at is not None:
        await _to_verifying(s, incident, inv, now)
        return

    if result.eligible and collected.history is not None and result.target_revision:
        await _propose(s, incident, service, inv, result, collected, now)
        return

    reason = "; ".join(result.reasons) or f"investigation outcome {report.outcome.value}"
    await transition_incident(
        s,
        incident_id,
        expected=IncidentState.INVESTIGATING,
        new=IncidentState.ESCALATED,
        now=now,
        escalation_reason=reason,
    )
    await audit(
        s,
        incident_id=incident_id,
        actor="worker",
        event_type="incident_escalated",
        now=now,
        details={"reason": reason},
    )


async def _to_verifying(
    s: AsyncSession, incident: Incident, inv: Investigation, now: datetime
) -> None:
    assert incident.closed_signal_at is not None
    await transition_incident(
        s, incident.id, expected=IncidentState.INVESTIGATING, new=IncidentState.VERIFYING, now=now
    )
    await jobs.enqueue(
        s,
        type="verify",
        aggregate_id=incident.id,
        dedup_key=verify_dedup_key(incident.id, f"closed-{inv.attempt}"),
        payload={"action_id": None, "observe_from": incident.closed_signal_at.isoformat()},
        now=now,
    )
    await audit(
        s,
        incident_id=incident.id,
        actor="worker",
        event_type="verification_requested",
        now=now,
        details={"reason": "alert closed before any action"},
    )


async def _propose(
    s: AsyncSession,
    incident: Incident,
    service: Service,
    inv: Investigation,
    result: PolicyResult,
    collected: Collected,
    now: datetime,
) -> None:
    assert collected.history is not None and result.target_revision is not None
    cfg = policy_for(result.policy_version)
    top = InvestigationReport.model_validate(inv.report).top()
    proposal = build_proposal(
        service=service_resource(service),
        investigation_id=str(inv.id),
        current_traffic=collected.history.current_traffic,
        etag=collected.history.etag,
        target_revision=result.target_revision,
        evidence_ids=top.supporting_evidence_ids if top else [],
        policy_version=result.policy_version,
        expires_at=now + cfg.proposal_ttl,
    )
    action = Action(
        id=uuid.uuid4(),
        incident_id=incident.id,
        investigation_id=inv.id,
        service_id=service.id,
        type="traffic_shift",
        target_revision=proposal.target_revision,
        before_traffic=proposal.before_traffic,
        after_traffic=proposal.after_traffic,
        service_etag=proposal.etag,
        evidence_ids=proposal.evidence_ids,
        policy_version=proposal.policy_version,
        proposal_hash=proposal.hash(),
        expires_at=proposal.expires_at,
        state=ActionState.PROPOSED.value,
    )
    s.add(action)
    await s.flush()
    await transition_incident(
        s,
        incident.id,
        expected=IncidentState.INVESTIGATING,
        new=IncidentState.AWAITING_APPROVAL,
        now=now,
    )
    await jobs.enqueue(
        s,
        type="expire_action",
        aggregate_id=incident.id,
        dedup_key=expire_dedup_key(action.id),
        payload={"action_id": str(action.id)},
        run_at=proposal.expires_at,
        now=now,
    )
    await audit(
        s,
        incident_id=incident.id,
        actor="policy",
        event_type="action_proposed",
        now=now,
        details={
            "action_id": str(action.id),
            "change": describe_change(proposal.before_traffic, proposal.after_traffic),
            "expires_at": proposal.expires_at.isoformat(),
            "proposal_hash": action.proposal_hash,
        },
    )
