"""Operator read routes, the evidence rows, the Markdown export, and reruns.

GET  /v1/incidents                       viewer   cursor-paginated; filter by state, service,
                                                  severity, and text (q)
GET  /v1/incidents/{id}                  viewer   state, latest report, policy, action, verification
GET  /v1/incidents/{id}/timeline         viewer   audit events in order
GET  /v1/incidents/{id}/report           viewer   Markdown export
POST /v1/incidents/{id}/investigations   operator new attempt; needs Idempotency-Key; 202
GET  /v1/investigations/{id}/evidence    viewer   sanitized evidence rows
"""

from __future__ import annotations

import base64
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Query, Response, status
from pydantic import BaseModel, TypeAdapter
from sqlalchemy import ColumnElement, String, and_, bindparam, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from rr_api.auth import OperatorRole, ViewerSession
from rr_api.deps import ClockDep, SessionsDep
from rr_api.read_cache import ViewerRead
from rr_api.report import render_markdown
from rr_db import jobs
from rr_db.engine import transaction
from rr_db.models import (
    Action,
    AuditEvent,
    Decision,
    Evidence,
    Incident,
    Investigation,
    Job,
    Service,
    VerificationRun,
)
from rr_db.repositories import audit
from rr_domain.proposal import describe_change
from rr_domain.recovery import RECOVERY_POLICIES
from rr_domain.states import IncidentState

router = APIRouter(prefix="/v1", tags=["incidents"])

ACTIVE = {
    IncidentState.OPEN,
    IncidentState.INVESTIGATING,
    IncidentState.AWAITING_APPROVAL,
    IncidentState.REMEDIATING,
    IncidentState.VERIFYING,
}


# ------------------------------------------------------------------ shapes


class IncidentSummary(BaseModel):
    id: uuid.UUID
    service: str
    env: str
    state: str
    severity: str
    symptom: str
    summary: str
    opened_at: datetime
    updated_at: datetime
    closed_signal_at: datetime | None
    resolved_at: datetime | None
    escalation_reason: str | None
    active: bool


class IncidentPage(BaseModel):
    items: list[IncidentSummary]
    next_cursor: str | None


def _summary(i: Incident, svc: Service) -> IncidentSummary:
    return IncidentSummary(
        id=i.id,
        service=svc.name,
        env=svc.env,
        state=i.state,
        severity=i.severity,
        symptom=i.symptom,
        summary=i.summary,
        opened_at=i.opened_at,
        updated_at=i.updated_at,
        closed_signal_at=i.closed_signal_at,
        resolved_at=i.resolved_at,
        escalation_reason=i.escalation_reason,
        active=IncidentState(i.state) in ACTIVE,
    )


def _encode_cursor(opened_at: datetime, id_: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{opened_at.isoformat()}|{id_}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        at, id_ = base64.urlsafe_b64decode(cursor.encode()).decode().split("|", 1)
        return datetime.fromisoformat(at), uuid.UUID(id_)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "bad cursor") from exc


# Reuse the statement shapes across dashboard polls. Bind each request's values
# separately. No response or authorization data survives the request.
_PAGE = (
    select(
        Incident.id,
        Service.name.label("service"),
        Service.env,
        Incident.state,
        Incident.severity,
        Incident.symptom,
        Incident.summary,
        Incident.opened_at,
        Incident.updated_at,
        Incident.closed_signal_at,
        Incident.resolved_at,
        Incident.escalation_reason,
        Incident.state.in_(ACTIVE).label("active"),
    )
    .join(Service, Service.id == Incident.service_id)
    .order_by(Incident.opened_at.desc(), Incident.id.desc())
    .limit(bindparam("page_size"))
)

# One decision at most per action. Keep the two one-to-many collections
# separate to avoid multiplying attempts by verification runs.
_DETAIL = (
    select(Incident, Service, Action, Decision)
    .select_from(Incident)
    .join(Service, Service.id == Incident.service_id)
    .outerjoin(Action, Action.incident_id == Incident.id)
    .outerjoin(Decision, Decision.action_id == Action.id)
    .where(Incident.id == bindparam("incident_id"))
    .order_by(Action.created_at.desc(), Action.id.desc())
    .limit(1)
)
_ATTEMPTS = (
    select(Investigation)
    .where(Investigation.incident_id == bindparam("incident_id"))
    .order_by(Investigation.attempt.desc())
)
_RUNS = (
    select(VerificationRun)
    .where(VerificationRun.incident_id == bindparam("incident_id"))
    .order_by(VerificationRun.started_at)
)
_TIMELINE = (
    select(
        AuditEvent.at,
        AuditEvent.actor,
        AuditEvent.event_type,
        AuditEvent.details,
        AuditEvent.correlation_id,
    )
    .select_from(Incident)
    .outerjoin(AuditEvent, AuditEvent.incident_id == Incident.id)
    .where(Incident.id == bindparam("incident_id"))
    .order_by(AuditEvent.seq)
)


# ------------------------------------------------------------------ list / detail


def _matches(text: str) -> ColumnElement[bool]:
    """Case-insensitive substring over what an operator searches for: the service, the
    symptom, the alert summary, the escalation reason, or the start of the incident id.
    LIKE wildcards in the text are matched literally."""
    pattern = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return or_(
        Service.name.ilike(pattern, escape="\\"),
        Incident.symptom.ilike(pattern, escape="\\"),
        Incident.summary.ilike(pattern, escape="\\"),
        Incident.escalation_reason.ilike(pattern, escape="\\"),
        Incident.id.cast(String).startswith(text.lower(), autoescape=True),
    )


@router.get("/incidents", response_model=IncidentPage)
async def list_incidents(
    s: ViewerSession,
    state: Annotated[list[IncidentState] | None, Query()] = None,
    service: str | None = None,
    severity: str | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: str | None = None,
) -> IncidentPage | Response:
    q = (q or "").strip() or None
    read = ViewerRead(s, "page", limit, tuple(state or []), service, severity, q, cursor)
    if cached := read.hit():
        return cached
    stmt = _PAGE
    if state:
        stmt = stmt.where(Incident.state.in_(state))
    if service:
        stmt = stmt.where(Service.name == service)
    if severity:
        stmt = stmt.where(Incident.severity == severity)
    if q:
        stmt = stmt.where(_matches(q))
    if cursor:
        at, id_ = _decode_cursor(cursor)
        stmt = stmt.where(
            or_(Incident.opened_at < at, and_(Incident.opened_at == at, Incident.id < id_))
        )
    rows = (await s.execute(stmt, {"page_size": limit + 1})).mappings().all()
    items = [IncidentSummary.model_validate(row) for row in rows[:limit]]
    nxt = _encode_cursor(items[-1].opened_at, items[-1].id) if len(rows) > limit else None
    page = IncidentPage(items=items, next_cursor=nxt)
    if read.cache is not None:
        return await read.store(page.model_dump_json().encode())
    return page


async def incident_detail(s: AsyncSession, incident_id: uuid.UUID) -> dict[str, Any]:
    params = {"incident_id": incident_id}
    row = (await s.execute(_DETAIL, params)).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "incident not found")
    incident, svc, action, decision = row
    invs = (await s.scalars(_ATTEMPTS, params)).all()
    latest = invs[0] if invs else None
    runs = (await s.scalars(_RUNS, params)).all()
    return {
        "incident": _summary(incident, svc).model_dump(mode="json"),
        "service": {
            "name": svc.name,
            "project": svc.project,
            "region": svc.region,
            "env": svc.env,
            "rollback_enabled": svc.rollback_enabled,
        },
        "investigation": _investigation(latest) if latest else None,
        "attempts": [{"id": str(i.id), "attempt": i.attempt, "status": i.status} for i in invs],
        "action": _action(action, decision) if action else None,
        "verification": [_run(r) for r in runs],
        "recovery_policy": _recovery_criteria(),
    }


def _recovery_criteria() -> dict[str, Any]:
    """What 'recovered' means, so the approval panel can say it before anyone approves."""
    cfg = RECOVERY_POLICIES["v1"]
    return {
        "version": cfg.version,
        "max_error_rate_pct": cfg.max_error_rate * 100,
        "windows": cfg.windows,
        "min_requests": cfg.min_requests,
        "min_probe_streak": cfg.min_probe_streak,
        "ingestion_lag_min": int(cfg.ingestion_lag.total_seconds() // 60),
        "observation_min": int(cfg.observation.total_seconds() // 60),
    }


def _investigation(i: Investigation) -> dict[str, Any]:
    return {
        "id": str(i.id),
        "attempt": i.attempt,
        "status": i.status,
        "cutoff_at": i.cutoff_at.isoformat() if i.cutoff_at else None,
        "report": i.report,
        "report_source": i.report_source,
        "features": i.features,
        "policy": {"outcome": i.policy_outcome, "reasons": i.policy_reasons or []},
        "model_id": i.model_id,
        "prompt_version": i.prompt_version,
        "tool_calls": len(i.tool_calls or []),
        "validation_errors": i.validation_errors or [],
        "unsupported_claims_before_validation": i.unsupported_claims_before_validation,
        "input_tokens": i.input_tokens,
        "output_tokens": i.output_tokens,
        "cost_usd": float(i.cost_usd),
        "latency_ms": i.latency_ms,
        "started_at": i.started_at.isoformat() if i.started_at else None,
        "finished_at": i.finished_at.isoformat() if i.finished_at else None,
    }


def _action(a: Action, d: Decision | None) -> dict[str, Any]:
    return {
        "id": str(a.id),
        "state": a.state,
        "version": a.version,
        "target_revision": a.target_revision,
        "before_traffic": a.before_traffic,
        "after_traffic": a.after_traffic,
        "change": describe_change(a.before_traffic, a.after_traffic),
        "service_etag": a.service_etag,
        "evidence_ids": a.evidence_ids,
        "policy_version": a.policy_version,
        "proposal_hash": a.proposal_hash,
        "expires_at": a.expires_at.isoformat(),
        "applied_at": a.applied_at.isoformat() if a.applied_at else None,
        "error": a.error,
        "decision": None
        if d is None
        else {
            "decision": d.decision,
            "actor": d.actor_id,
            "reason": d.reason,
            "decided_at": d.decided_at.isoformat(),
        },
    }


def _run(r: VerificationRun) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "action_id": str(r.action_id) if r.action_id else None,
        "outcome": r.outcome,
        "windows": r.windows,
        "probe_results": r.probe_results,
        "reasons": r.reasons,
        "observe_from": r.observe_from.isoformat(),
        "deadline_at": r.deadline_at.isoformat(),
        "started_at": r.started_at.isoformat(),
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
    }


_DETAIL_JSON = TypeAdapter(dict[str, Any])
_TIMELINE_JSON = TypeAdapter(list[dict[str, Any]])


@router.get("/incidents/{incident_id}", response_model=dict[str, Any])
async def get_incident(incident_id: uuid.UUID, s: ViewerSession) -> dict[str, Any] | Response:
    read = ViewerRead(s, "detail", incident_id)
    if cached := read.hit():
        return cached
    detail = await incident_detail(s, incident_id)
    if read.cache is not None:
        return await read.store(_DETAIL_JSON.dump_json(detail))
    return detail


@router.get("/incidents/{incident_id}/timeline", response_model=list[dict[str, Any]])
async def timeline(incident_id: uuid.UUID, s: ViewerSession) -> list[dict[str, Any]] | Response:
    read = ViewerRead(s, "timeline", incident_id)
    if cached := read.hit():
        return cached
    events = (await s.execute(_TIMELINE, {"incident_id": incident_id})).all()
    if not events:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "incident not found")
    # Existing incident with no audit entries gives one null-extended row.
    if events[0].at is None:
        return []
    result = [
        {
            "at": e.at.isoformat(),
            "actor": e.actor,
            "event_type": e.event_type,
            "details": e.details,
            "correlation_id": e.correlation_id,
        }
        for e in events
    ]
    if read.cache is not None:
        return await read.store(_TIMELINE_JSON.dump_json(result))
    return result


@router.get("/incidents/{incident_id}/report")
async def report_markdown(incident_id: uuid.UUID, s: ViewerSession) -> Response:
    detail = await incident_detail(s, incident_id)
    return Response(render_markdown(detail), media_type="text/markdown; charset=utf-8")


@router.get("/investigations/{investigation_id}/evidence")
async def evidence(investigation_id: uuid.UUID, s: ViewerSession) -> list[dict[str, Any]]:
    if await s.get(Investigation, investigation_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "investigation not found")
    rows = (
        (
            await s.execute(
                select(Evidence)
                .where(Evidence.investigation_id == investigation_id)
                .order_by(Evidence.kind, Evidence.evidence_key)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": r.evidence_key,
            "kind": r.kind,
            "revision": r.revision,
            "window_start": r.window_start.isoformat() if r.window_start else None,
            "window_end": r.window_end.isoformat() if r.window_end else None,
            "observations": r.observations,
            "source_locator": r.source_locator,
            "sha256": r.sha256,
        }
        for r in rows
    ]


# ------------------------------------------------------------------ rerun


class RerunOut(BaseModel):
    investigation_id: uuid.UUID
    attempt: int


@router.post(
    "/incidents/{incident_id}/investigations",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RerunOut,
)
async def rerun(
    incident_id: uuid.UUID,
    principal: OperatorRole,
    sessions: SessionsDep,
    clock: ClockDep,
    idempotency_key: Annotated[str | None, Header(max_length=128)] = None,
) -> RerunOut:
    if not idempotency_key:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Idempotency-Key is required")
    dedup = f"rerun:{incident_id}:{idempotency_key}"
    now = clock.now()
    async with transaction(sessions) as s:
        incident = await s.get(Incident, incident_id, with_for_update=True)
        if incident is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "incident not found")
        existing = (await s.execute(select(Job).where(Job.dedup_key == dedup))).scalar_one_or_none()
        if existing is not None:
            return RerunOut(
                investigation_id=uuid.UUID(existing.payload["investigation_id"]),
                attempt=int(existing.payload["attempt"]),
            )
        # "Running" means an investigate job is still queued or running. An investigation
        # row left pending by a dead-lettered or skipped job would otherwise block every
        # rerun for good.
        running = (
            await s.execute(
                select(func.count())
                .select_from(Job)
                .where(
                    Job.type == "investigate",
                    Job.aggregate_id == incident_id,
                    Job.status.in_(["pending", "running"]),
                )
            )
        ).scalar_one()
        if running or incident.state != IncidentState.ESCALATED.value:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "an investigation is running"
                if running
                else f"incident is {incident.state}; reruns start from ESCALATED",
            )
        # Close out investigations no job will ever finish, so they stop reading as running.
        await s.execute(
            update(Investigation)
            .where(
                Investigation.incident_id == incident_id,
                Investigation.status.in_(["pending", "running"]),
            )
            .values(status="failed")
        )
        attempt = (
            await s.execute(
                select(func.coalesce(func.max(Investigation.attempt), 0)).where(
                    Investigation.incident_id == incident_id
                )
            )
        ).scalar_one() + 1
        inv = Investigation(
            id=uuid.uuid4(), incident_id=incident_id, attempt=attempt, status="pending"
        )
        s.add(inv)
        await jobs.enqueue(
            s,
            type="investigate",
            aggregate_id=incident_id,
            dedup_key=dedup,
            payload={"attempt": attempt, "investigation_id": str(inv.id)},
            now=now,
        )
        await audit(
            s,
            incident_id=incident_id,
            actor=principal.actor,
            event_type="investigation_requested",
            now=now,
            details={"attempt": attempt, "investigation_id": str(inv.id)},
        )
    return RerunOut(investigation_id=inv.id, attempt=attempt)
