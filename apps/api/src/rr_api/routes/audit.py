"""The audit log across every incident, for review and export.

GET /v1/audit          viewer   newest first, paged on seq; filter by event type, actor, service
GET /v1/audit/types    viewer   the event types that occur, for the filter
GET /v1/audit.csv      viewer   the same filters as a CSV download, at most 10 000 rows

Events written in one transaction share ``at``, so ``seq`` (insertion order) is the only
stable order and the cursor. Reads only: the table is insert-only.
"""

from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel
from sqlalchemy import Select, select

from rr_api.auth import ViewerSession
from rr_db.models import AuditEvent, Incident, Service

router = APIRouter(prefix="/v1", tags=["audit"])

CSV_MAX_ROWS = 10_000
# A spreadsheet runs a cell that starts with one of these as a formula.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


class AuditRow(BaseModel):
    seq: int
    at: datetime
    actor: str
    event_type: str
    incident_id: uuid.UUID | None
    service: str | None
    correlation_id: str | None
    details: dict[str, Any]


class AuditPage(BaseModel):
    items: list[AuditRow]
    next_cursor: int | None


Text = Annotated[str | None, Query(max_length=100)]


def _query(event_type: str | None, actor: str | None, service: str | None) -> Select[Any]:
    stmt = (
        select(
            AuditEvent.seq,
            AuditEvent.at,
            AuditEvent.actor,
            AuditEvent.event_type,
            AuditEvent.incident_id,
            Service.name.label("service"),
            AuditEvent.correlation_id,
            AuditEvent.details,
        )
        .outerjoin(Incident, Incident.id == AuditEvent.incident_id)
        .outerjoin(Service, Service.id == Incident.service_id)
        .order_by(AuditEvent.seq.desc())
    )
    if event_type:
        stmt = stmt.where(AuditEvent.event_type == event_type)
    if actor := (actor or "").strip():
        stmt = stmt.where(AuditEvent.actor.icontains(actor, autoescape=True))
    if service:
        stmt = stmt.where(Service.name == service)
    return stmt


@router.get("/audit", response_model=AuditPage)
async def audit_log(
    s: ViewerSession,
    event_type: Text = None,
    actor: Text = None,
    service: Text = None,
    cursor: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AuditPage:
    stmt = _query(event_type, actor, service)
    if cursor is not None:
        stmt = stmt.where(AuditEvent.seq < cursor)
    rows = (await s.execute(stmt.limit(limit + 1))).mappings().all()
    items = [AuditRow.model_validate(r) for r in rows[:limit]]
    return AuditPage(items=items, next_cursor=items[-1].seq if len(rows) > limit else None)


@router.get("/audit/types", response_model=list[str])
async def audit_types(s: ViewerSession) -> list[str]:
    stmt = select(AuditEvent.event_type).distinct().order_by(AuditEvent.event_type)
    return list(await s.scalars(stmt))


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


@router.get("/audit.csv")
async def audit_csv(
    s: ViewerSession,
    event_type: Text = None,
    actor: Text = None,
    service: Text = None,
) -> Response:
    rows = (await s.execute(_query(event_type, actor, service).limit(CSV_MAX_ROWS))).all()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(
        ["seq", "at", "actor", "event_type", "service", "incident_id", "correlation_id", "details"]
    )
    for r in rows:
        w.writerow(
            _cell(v)
            for v in (
                r.seq,
                r.at.isoformat(),
                r.actor,
                r.event_type,
                r.service,
                r.incident_id,
                r.correlation_id,
                json.dumps(r.details, sort_keys=True, separators=(",", ":")),
            )
        )
    return Response(
        out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="audit-log.csv"',
            "Cache-Control": "no-store",
        },
    )
