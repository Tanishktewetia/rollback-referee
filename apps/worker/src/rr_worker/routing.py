"""Where the incident goes after its investigation.

- The alert already closed: go to VERIFYING and prove the recovery. A stopped alert is
  a signal to check, never a pass.
- Otherwise: ESCALATED with the report attached for a human.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from rr_common.settings import Settings
from rr_db import jobs
from rr_db.models import Incident, Investigation
from rr_db.repositories import audit, transition_incident
from rr_domain.states import IncidentState
from rr_worker.evidence import Collected


def verify_dedup_key(incident_id: uuid.UUID, tag: str) -> str:
    return f"verify:{incident_id}:{tag}"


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
    report = inv.report or {}

    if incident.closed_signal_at is not None:
        await transition_incident(
            s,
            incident_id,
            expected=IncidentState.INVESTIGATING,
            new=IncidentState.VERIFYING,
            now=now,
        )
        await jobs.enqueue(
            s,
            type="verify",
            aggregate_id=incident_id,
            dedup_key=verify_dedup_key(incident_id, f"closed-{inv.attempt}"),
            payload={"action_id": None, "observe_from": incident.closed_signal_at.isoformat()},
            now=now,
        )
        await audit(
            s,
            incident_id=incident_id,
            actor="worker",
            event_type="verification_requested",
            now=now,
            details={"reason": "alert closed before any action"},
        )
        return

    reason = f"investigation outcome {report.get('outcome')}; no action proposed"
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
