"""Action lifecycle steps shared by the API, the worker and the sweep."""

from __future__ import annotations

import contextlib
import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from rr_db.models import Action, Incident
from rr_db.repositories import Conflict, audit, transition_action, transition_incident
from rr_domain.states import ActionState, IncidentState


async def expire_action(s: AsyncSession, action_id: uuid.UUID, now: datetime) -> bool:
    """PROPOSED past its expiry -> EXPIRED, and the incident escalates. False if not due."""
    action = await s.get(Action, action_id, with_for_update=True)
    if action is None or action.state != ActionState.PROPOSED.value or now < action.expires_at:
        return False
    await transition_action(
        s, action.id, expected=ActionState.PROPOSED, new=ActionState.EXPIRED, now=now
    )
    reason = "proposal expired without a decision"
    incident = await s.get(Incident, action.incident_id, with_for_update=True)
    if incident is not None and incident.state == IncidentState.AWAITING_APPROVAL.value:
        with contextlib.suppress(Conflict):
            await transition_incident(
                s,
                incident.id,
                expected=IncidentState.AWAITING_APPROVAL,
                new=IncidentState.ESCALATED,
                now=now,
                escalation_reason=reason,
            )
    await audit(
        s,
        incident_id=action.incident_id,
        actor="system",
        event_type="action_expired",
        now=now,
        details={"action_id": str(action.id), "reason": reason},
    )
    return True
