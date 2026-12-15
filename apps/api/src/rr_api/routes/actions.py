"""POST /v1/actions/{id}/decision: a human approves or rejects exactly what they saw.

The request carries the proposal_hash the operator saw and the action version. The
decision, the action's new state, the execution job and the audit row commit together.

- 403: caller lacks the operator role
- 404: no such action
- 409: hash or version mismatch, expired (the action is marked EXPIRED), already
  decided differently, not PROPOSED any more, or another action is in flight
- 200: the decision, including when the same decision is sent again
"""

from __future__ import annotations

import contextlib
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_api.auth import OperatorRole
from rr_api.deps import ClockDep, SessionsDep
from rr_db import jobs
from rr_db.actions import expire_action
from rr_db.engine import transaction
from rr_db.models import Action, Decision, Job
from rr_db.repositories import Conflict, audit, transition_action, transition_incident
from rr_domain.states import ActionState, IncidentState

router = APIRouter(prefix="/v1/actions", tags=["actions"])


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    proposal_hash: str = Field(min_length=64, max_length=64)
    expected_version: int = Field(ge=1)
    reason: str = Field(default="", max_length=1000)


class DecisionOut(BaseModel):
    action_id: uuid.UUID
    decision: str
    actor: str
    decided_at: datetime
    action_state: str
    action_version: int
    reason: str


async def _dispatch_now(
    request: Request, sessions: async_sessionmaker[AsyncSession], action_id: uuid.UUID
) -> None:
    """With Cloud Tasks, wake the executor now instead of at the next sweep."""
    from rr_api.routes.internal import dispatcher

    d = dispatcher(request)
    if d.settings.job_dispatch != "cloud_tasks":
        return
    async with sessions() as s:
        job = (
            await s.execute(select(Job).where(Job.dedup_key == execute_dedup_key(action_id)))
        ).scalar_one_or_none()
    if job is not None:
        await d.dispatch([job])


def execute_dedup_key(action_id: uuid.UUID) -> str:
    return f"execute:{action_id}"


def _out(d: Decision, a: Action) -> DecisionOut:
    return DecisionOut(
        action_id=a.id,
        decision=d.decision,
        actor=d.actor_id,
        decided_at=d.decided_at,
        action_state=a.state,
        action_version=a.version,
        reason=d.reason,
    )


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, detail)


@router.post("/{action_id}/decision", response_model=DecisionOut)
async def decide(
    action_id: uuid.UUID,
    body: DecisionIn,
    principal: OperatorRole,
    sessions: SessionsDep,
    clock: ClockDep,
    request: Request = None,  # type: ignore[assignment]  # injected by FastAPI
) -> DecisionOut:
    now = clock.now()
    expired = False
    result: DecisionOut | None = None
    try:
        async with transaction(sessions) as s:
            action = await s.get(Action, action_id, with_for_update=True)
            if action is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "action not found")
            prior = (
                await s.execute(select(Decision).where(Decision.action_id == action_id))
            ).scalar_one_or_none()
            if prior is not None:
                if prior.decision == body.decision and prior.proposal_hash == body.proposal_hash:
                    return _out(prior, action)  # the same decision again: idempotent
                raise _conflict(f"already decided: {prior.decision} by {prior.actor_id}")
            if action.state != ActionState.PROPOSED.value:
                raise _conflict(f"action is {action.state}, not PROPOSED")
            if body.proposal_hash != action.proposal_hash:
                raise _conflict("proposal_hash does not match the current proposal")
            if body.expected_version != action.version:
                raise _conflict(f"action version is {action.version}, not {body.expected_version}")
            if now >= action.expires_at:
                expired = await expire_action(s, action.id, now)
            else:
                decision = Decision(
                    id=uuid.uuid4(),
                    action_id=action.id,
                    actor_id=principal.actor,
                    decision=body.decision,
                    proposal_hash=body.proposal_hash,
                    reason=body.reason,
                    decided_at=now,
                )
                s.add(decision)
                if body.decision == "approve":
                    updated = await _approve(s, action, principal.actor, now, body.reason)
                else:
                    updated = await _reject(s, action, principal.actor, body.reason, now)
                result = _out(decision, updated)
    except IntegrityError as exc:
        # uq_actions_service_in_flight: another action for this service is executing.
        raise _conflict("another action for this service is approved or in flight") from exc
    if result is not None:
        if request is not None and result.action_state == ActionState.APPROVED.value:
            await _dispatch_now(request, sessions, action_id)
        return result
    # Only the expiry path gets here: EXPIRED is committed, then the caller hears 409.
    raise _conflict("proposal expired" if expired else "proposal is no longer pending")


async def _approve(
    s: AsyncSession, action: Action, actor: str, now: datetime, reason: str
) -> Action:
    updated = await transition_action(
        s,
        action.id,
        expected=ActionState.PROPOSED,
        new=ActionState.APPROVED,
        now=now,
        expected_version=action.version,
    )
    await jobs.enqueue(
        s,
        type="execute",
        aggregate_id=action.incident_id,
        dedup_key=execute_dedup_key(action.id),
        payload={"action_id": str(action.id), "incident_id": str(action.incident_id)},
        now=now,
    )
    await audit(
        s,
        incident_id=action.incident_id,
        actor=actor,
        event_type="action_approved",
        now=now,
        details={
            "action_id": str(action.id),
            "proposal_hash": action.proposal_hash,
            "reason": reason,
        },
    )
    return updated


async def _reject(
    s: AsyncSession, action: Action, actor: str, reason: str, now: datetime
) -> Action:
    updated = await transition_action(
        s,
        action.id,
        expected=ActionState.PROPOSED,
        new=ActionState.REJECTED,
        now=now,
        expected_version=action.version,
    )
    why = f"rejected by {actor}" + (f": {reason}" if reason else "")
    # If the incident already moved on (the alert closed, say), it keeps its state.
    with contextlib.suppress(Conflict):
        await transition_incident(
            s,
            action.incident_id,
            expected=IncidentState.AWAITING_APPROVAL,
            new=IncidentState.ESCALATED,
            now=now,
            escalation_reason=why,
        )
    await audit(
        s,
        incident_id=action.incident_id,
        actor=actor,
        event_type="action_rejected",
        now=now,
        details={"action_id": str(action.id), "reason": reason},
    )
    return updated
