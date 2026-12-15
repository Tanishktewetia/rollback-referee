"""Small, explicit data-access helpers.

State changes are compare-and-set: ``UPDATE … WHERE id = :id AND state = :expected
[AND version = :v]``. Zero rows updated means someone else got there first; callers
turn that into a 409 or a no-op, never into a blind overwrite.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from rr_db.models import Action, AuditEvent, Incident, Service
from rr_domain.ports import ServiceRef
from rr_domain.states import (
    ActionState,
    IncidentState,
    check_action_transition,
    check_incident_transition,
)


class Conflict(RuntimeError):
    """A compare-and-set update matched no row."""


async def audit(
    session: AsyncSession,
    *,
    incident_id: uuid.UUID | None,
    actor: str,
    event_type: str,
    now: datetime,
    details: dict[str, Any] | None = None,
    correlation_id: str | None = None,
) -> None:
    session.add(
        AuditEvent(
            id=uuid.uuid4(),
            incident_id=incident_id,
            actor=actor,
            event_type=event_type,
            details=details or {},
            correlation_id=correlation_id,
            at=now,
        )
    )
    await session.flush()


async def transition_incident(
    session: AsyncSession,
    incident_id: uuid.UUID,
    *,
    expected: IncidentState | Iterable[IncidentState],
    new: IncidentState,
    now: datetime,
    expected_version: int | None = None,
    **fields: Any,
) -> Incident:
    """Move an incident if it is still in ``expected``. Raises ``Conflict`` otherwise."""
    allowed = [expected] if isinstance(expected, IncidentState) else list(expected)
    for src in allowed:
        check_incident_transition(src, new)
    conds = [Incident.id == incident_id, Incident.state.in_([s.value for s in allowed])]
    if expected_version is not None:
        conds.append(Incident.version == expected_version)
    if new is IncidentState.RESOLVED:
        fields.setdefault("resolved_at", now)
    row = (
        await session.execute(
            update(Incident)
            .where(*conds)
            .values(state=new.value, version=Incident.version + 1, updated_at=now, **fields)
            .returning(Incident)
        )
    ).scalar_one_or_none()
    if row is None:
        raise Conflict(f"incident {incident_id} is not in {[s.value for s in allowed]}")
    return row


async def transition_action(
    session: AsyncSession,
    action_id: uuid.UUID,
    *,
    expected: ActionState | Iterable[ActionState],
    new: ActionState,
    now: datetime,
    expected_version: int | None = None,
    **fields: Any,
) -> Action:
    allowed = [expected] if isinstance(expected, ActionState) else list(expected)
    for src in allowed:
        check_action_transition(src, new)
    conds = [Action.id == action_id, Action.state.in_([s.value for s in allowed])]
    if expected_version is not None:
        conds.append(Action.version == expected_version)
    row = (
        await session.execute(
            update(Action)
            .where(*conds)
            .values(state=new.value, version=Action.version + 1, updated_at=now, **fields)
            .returning(Action)
        )
    ).scalar_one_or_none()
    if row is None:
        raise Conflict(f"action {action_id} is not in {[s.value for s in allowed]}")
    return row


async def find_service(
    session: AsyncSession, *, project: str, region: str, name: str, env: str | None = None
) -> Service | None:
    stmt = select(Service).where(
        Service.project == project, Service.region == region, Service.name == name
    )
    if env is not None:
        stmt = stmt.where(Service.env == env)
    return (await session.execute(stmt.limit(1))).scalar_one_or_none()


async def upsert_service(
    session: AsyncSession,
    *,
    project: str,
    region: str,
    env: str,
    name: str,
    owner: str = "",
    rollback_enabled: bool = False,
    probe_id: str | None = None,
    policy_version: str = "v1",
) -> Service:
    stmt = (
        insert(Service)
        .values(
            id=uuid.uuid4(),
            project=project,
            region=region,
            env=env,
            name=name,
            owner=owner,
            rollback_enabled=rollback_enabled,
            probe_id=probe_id,
            policy_version=policy_version,
        )
        .on_conflict_do_update(
            index_elements=["project", "region", "env", "name"],
            set_={
                "owner": owner,
                "rollback_enabled": rollback_enabled,
                "probe_id": probe_id,
                "policy_version": policy_version,
            },
        )
        .returning(Service)
    )
    return (await session.execute(stmt)).scalar_one()


def service_ref(service: Service) -> ServiceRef:
    return ServiceRef(
        project=service.project, region=service.region, env=service.env, name=service.name
    )
