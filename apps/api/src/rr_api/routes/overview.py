"""Fleet-wide reads for the dashboard's overview and services pages.

GET /v1/overview   viewer   counts for the last 14 UTC days, open approvals, outcomes per day
GET /v1/services   viewer   the service allowlist with each service's incident activity

Both are computed from the incident, action and service tables on every call. They are
small aggregate queries, so they don't take part in the per-snapshot read cache.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import ColumnElement, Date, Float, case, cast, func, select
from sqlalchemy.orm import InstrumentedAttribute

from rr_api.auth import ViewerSession
from rr_api.deps import ClockDep
from rr_api.routes.incidents import ACTIVE
from rr_db.models import Action, Incident, Service
from rr_domain.states import ActionState, IncidentState

router = APIRouter(prefix="/v1", tags=["overview"])

WINDOW_DAYS = 14


class PendingApproval(BaseModel):
    incident_id: uuid.UUID
    action_id: uuid.UUID
    service: str
    env: str
    symptom: str
    target_revision: str
    expires_at: datetime


class DayOutcomes(BaseModel):
    """Incidents opened on one UTC day, by where they ended up."""

    day: date
    resolved: int
    escalated: int
    active: int


class Overview(BaseModel):
    generated_at: datetime
    window_days: int
    window_start: datetime
    active: int
    awaiting_approval: int
    opened: int
    resolved: int
    escalated: int
    rollbacks_applied: int
    median_minutes_to_resolve: float | None
    pending_approvals: list[PendingApproval]
    daily: list[DayOutcomes]


class ServiceActivity(BaseModel):
    id: uuid.UUID
    name: str
    env: str
    project: str
    region: str
    owner: str
    rollback_enabled: bool
    probe_configured: bool
    policy_version: str
    active_incidents: int
    incidents_in_window: int
    rollbacks_in_window: int
    last_incident_at: datetime | None


def _window_start(now: datetime) -> datetime:
    today = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=WINDOW_DAYS - 1)


def _utc_day(col: InstrumentedAttribute[datetime]) -> ColumnElement[date]:
    return cast(func.timezone("UTC", col), Date)


_ACTIVE_STATES = [s.value for s in ACTIVE]


@router.get("/overview", response_model=Overview)
async def overview(s: ViewerSession, clock: ClockDep) -> Overview:
    now = clock.now()
    start = _window_start(now)
    in_window = Incident.opened_at >= start

    counts = (
        await s.execute(
            select(
                func.count().filter(Incident.state.in_(_ACTIVE_STATES)),
                func.count().filter(Incident.state == IncidentState.AWAITING_APPROVAL.value),
                func.count().filter(in_window),
                func.count().filter(in_window, Incident.state == IncidentState.ESCALATED.value),
                func.count().filter(Incident.resolved_at >= start),
                func.percentile_cont(0.5)
                .within_group(
                    cast(func.extract("epoch", Incident.resolved_at - Incident.opened_at), Float)
                )
                .filter(Incident.resolved_at >= start),
            )
        )
    ).one()
    active, awaiting, opened, escalated, resolved, median_s = counts

    rollbacks = await s.scalar(
        select(func.count()).select_from(Action).where(Action.applied_at >= start)
    )

    pending_rows = (
        await s.execute(
            select(
                Incident.id.label("incident_id"),
                Action.id.label("action_id"),
                Service.name.label("service"),
                Service.env,
                Incident.symptom,
                Action.target_revision,
                Action.expires_at,
            )
            .join(Incident, Incident.id == Action.incident_id)
            .join(Service, Service.id == Incident.service_id)
            .where(
                Action.state == ActionState.PROPOSED.value,
                Incident.state == IncidentState.AWAITING_APPROVAL.value,
                Action.expires_at > now,
            )
            .order_by(Action.expires_at)
        )
    ).mappings()
    pending = [PendingApproval.model_validate(r) for r in pending_rows]

    day = _utc_day(Incident.opened_at)
    per_day = {
        d: (r, e, a)
        for d, r, e, a in await s.execute(
            select(
                day,
                func.count().filter(Incident.state == IncidentState.RESOLVED.value),
                func.count().filter(Incident.state == IncidentState.ESCALATED.value),
                func.count().filter(Incident.state.in_(_ACTIVE_STATES)),
            )
            .where(in_window)
            .group_by(day)
        )
    }
    days = [start.date() + timedelta(days=n) for n in range(WINDOW_DAYS)]
    daily = [
        DayOutcomes(day=d, resolved=r, escalated=e, active=a)
        for d in days
        for r, e, a in [per_day.get(d, (0, 0, 0))]
    ]

    return Overview(
        generated_at=now,
        window_days=WINDOW_DAYS,
        window_start=start,
        active=active,
        awaiting_approval=awaiting,
        opened=opened,
        resolved=resolved,
        escalated=escalated,
        rollbacks_applied=rollbacks or 0,
        median_minutes_to_resolve=round(median_s / 60, 1) if median_s is not None else None,
        pending_approvals=pending,
        daily=daily,
    )


@router.get("/services", response_model=list[ServiceActivity])
async def services(s: ViewerSession, clock: ClockDep) -> list[ServiceActivity]:
    start = _window_start(clock.now())
    incidents = (
        select(
            Incident.service_id,
            func.count().filter(Incident.state.in_(_ACTIVE_STATES)).label("active"),
            func.count().filter(Incident.opened_at >= start).label("in_window"),
            func.max(Incident.opened_at).label("last_at"),
        )
        .group_by(Incident.service_id)
        .subquery()
    )
    rollbacks = (
        select(Action.service_id, func.count().label("n"))
        .where(Action.applied_at >= start)
        .group_by(Action.service_id)
        .subquery()
    )
    rows = await s.execute(
        select(
            Service,
            func.coalesce(incidents.c.active, 0),
            func.coalesce(incidents.c.in_window, 0),
            func.coalesce(rollbacks.c.n, 0),
            incidents.c.last_at,
        )
        .outerjoin(incidents, incidents.c.service_id == Service.id)
        .outerjoin(rollbacks, rollbacks.c.service_id == Service.id)
        .order_by(
            case((func.coalesce(incidents.c.active, 0) > 0, 0), else_=1),
            Service.name,
            Service.env,
        )
    )
    return [
        ServiceActivity(
            id=svc.id,
            name=svc.name,
            env=svc.env,
            project=svc.project,
            region=svc.region,
            owner=svc.owner,
            rollback_enabled=svc.rollback_enabled,
            probe_configured=svc.probe_id is not None,
            policy_version=svc.policy_version,
            active_incidents=active,
            incidents_in_window=in_window,
            rollbacks_in_window=n_rollbacks,
            last_incident_at=last_at,
        )
        for svc, active, in_window, n_rollbacks, last_at in rows
    ]
