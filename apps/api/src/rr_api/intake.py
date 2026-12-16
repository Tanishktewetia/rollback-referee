"""Alert intake: one Pub/Sub message becomes at most one incident and one job.

Everything happens in one transaction: the alert event row (deduplicated on
``(provider, message_id)``), the incident upsert, the investigation job and the audit
row. The HTTP handler acknowledges Pub/Sub only after that commit, so an accepted
alert is never lost and a redelivery is a no-op.

Ordering: Cloud Monitoring can deliver ``closed`` before ``open``. A close with no
live incident is kept as an orphan event; when the open arrives, the new incident
adopts it and records ``closed_signal_at``. The investigation then routes the incident
to verification instead of proposing a change for a problem that already stopped.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from rr_db import jobs
from rr_db.models import Action, AlertEvent, Incident
from rr_db.repositories import audit, find_service, transition_action, transition_incident
from rr_domain.sanitize import sanitize
from rr_domain.schemas import MonitoringAlert, PubSubPush, Symptom
from rr_domain.states import ActionState, IncidentState

PROVIDER = "cloud_monitoring"

IntakeStatus = Literal[
    "created", "duplicate", "updated", "orphan_close", "ignored", "test", "unparseable"
]


@dataclass
class IntakeResult:
    status: IntakeStatus
    incident_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    detail: str = ""


def investigate_dedup_key(incident_id: uuid.UUID, attempt: int) -> str:
    return f"investigate:{incident_id}:{attempt}"


def verify_dedup_key(incident_id: uuid.UUID, tag: str) -> str:
    return f"verify:{incident_id}:{tag}"


async def process_push(session: AsyncSession, push: PubSubPush, now: datetime) -> IntakeResult:
    message_id = push.message.message_id
    try:
        body = push.message.decoded()
    except ValueError as exc:
        await audit(
            session,
            incident_id=None,
            actor="pubsub",
            event_type="alert_unparseable",
            now=now,
            details={"message_id": message_id, "error": str(exc)},
        )
        return IntakeResult("unparseable", detail=str(exc))

    if body.get("version") == "test":
        await _insert_event(session, message_id, "test", "test", None, body, None)
        return IntakeResult("test", detail="console test notification logged")

    try:
        alert = MonitoringAlert.model_validate(body)
    except ValidationError as exc:
        # Context can hold the raised exception, which JSONB cannot store, and the input
        # can be the whole payload. Location, message and type are enough to debug.
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        await audit(
            session,
            incident_id=None,
            actor="pubsub",
            event_type="alert_unparseable",
            now=now,
            details={"message_id": message_id, "error": errors[:3]},
        )
        return IntakeResult("unparseable", detail="payload does not match schema 1.2")

    inc = alert.incident
    labels = inc.resource.labels
    project = labels.get("project_id") or inc.scoping_project_id or ""
    region = labels.get("location", "")
    name = labels.get("service_name", "")
    service = await find_service(
        session, project=project, region=region, name=name, env=labels.get("env")
    )

    occurred = (alert.ended() if inc.state == "closed" else alert.started()) or now
    event_id = await _insert_event(
        session,
        message_id,
        inc.incident_id,
        inc.state,
        occurred,
        body,
        service.id if service else None,
    )
    if event_id is None:
        return IntakeResult("duplicate", detail=f"message {message_id} already processed")

    if service is None:
        await audit(
            session,
            incident_id=None,
            actor="pubsub",
            event_type="alert_unknown_service",
            now=now,
            details={"project": project, "region": region, "service": name},
        )
        return IntakeResult("ignored", detail=f"{project}/{region}/{name} is not registered")

    live = (
        await session.execute(
            select(Incident)
            .where(
                Incident.service_id == service.id,
                Incident.provider_incident_key == inc.incident_id,
                Incident.state != IncidentState.RESOLVED.value,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()

    if inc.state == "open":
        return await _on_open(session, alert, service.id, live, event_id, now)
    return await _on_close(session, live, event_id, occurred, now, service.id, inc.incident_id)


async def _on_open(
    session: AsyncSession,
    alert: MonitoringAlert,
    service_id: uuid.UUID,
    live: Incident | None,
    event_id: uuid.UUID,
    now: datetime,
) -> IntakeResult:
    inc = alert.incident
    if live is not None:
        await _link(session, event_id, live.id)
        await audit(
            session,
            incident_id=live.id,
            actor="pubsub",
            event_type="alert_duplicate_open",
            now=now,
            details={"provider_incident_key": inc.incident_id},
        )
        return IntakeResult("duplicate", incident_id=live.id)

    incident_id = uuid.uuid4()
    orphan_close = (
        await session.execute(
            select(AlertEvent)
            .where(
                AlertEvent.provider == PROVIDER,
                AlertEvent.provider_incident_key == inc.incident_id,
                AlertEvent.service_id == service_id,
                AlertEvent.event_type == "closed",
                AlertEvent.incident_id.is_(None),
            )
            .order_by(AlertEvent.occurred_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    # The investigation waits for opened_at plus the ingestion lag, so a start time in the
    # future (clock skew, a bad payload) must not postpone it: it began by now at the latest.
    opened_at = min(alert.started() or now, now)
    # An unknown symptom label (GCP allows 63 characters, the column holds 32) gets the
    # default the worker would use anyway; the raw label is kept in the audit.
    symptom_label = inc.policy_user_labels.get("symptom", Symptom.FIVE_XX_SPIKE.value)
    known = {s.value for s in Symptom}
    symptom = symptom_label if symptom_label in known else Symptom.FIVE_XX_SPIKE.value
    fixture = inc.policy_user_labels.get("rr_fixture")
    close_at = orphan_close.occurred_at if orphan_close else None
    stmt = (
        insert(Incident)
        .values(
            id=incident_id,
            service_id=service_id,
            provider_incident_key=inc.incident_id,
            state=IncidentState.OPEN.value,
            severity=(inc.severity or "unknown").lower()[:32],
            symptom=symptom,
            summary=inc.summary or inc.policy_name or "",
            telemetry_source=fixture[:128] if fixture else None,
            opened_at=opened_at,
            # A close stamped before the open (clock skew, a hand-written payload) would put
            # the verification deadline in the past: never record it earlier than the open.
            closed_signal_at=max(close_at, opened_at) if close_at else None,
            version=1,
        )
        # Two concurrent opens for the same key: the partial unique index decides.
        .on_conflict_do_nothing(
            index_elements=["service_id", "provider_incident_key"],
            # A literal, not a bind parameter: after 5 executions Postgres plans the
            # prepared statement generically, and a parameterized predicate can no longer
            # be matched to the partial index ("no unique or exclusion constraint").
            index_where=text("state <> 'RESOLVED'"),
        )
        .returning(Incident.id)
    )
    created = (await session.execute(stmt)).scalar_one_or_none()
    if created is None:
        return IntakeResult("duplicate", detail="concurrent open won the race")

    await _link(session, event_id, incident_id)
    if orphan_close is not None:
        await _link(session, orphan_close.id, incident_id)

    job_id = await jobs.enqueue(
        session,
        type="investigate",
        aggregate_id=incident_id,
        dedup_key=investigate_dedup_key(incident_id, 1),
        payload={"attempt": 1},
        now=now,
    )
    await audit(
        session,
        incident_id=incident_id,
        actor="pubsub",
        event_type="incident_opened",
        now=now,
        details={
            "provider_incident_key": inc.incident_id,
            "policy": inc.policy_name,
            "close_arrived_first": orphan_close is not None,
            **({"symptom_label": symptom_label[:200]} if symptom != symptom_label else {}),
        },
    )
    return IntakeResult("created", incident_id=incident_id, job_id=job_id)


async def _on_close(
    session: AsyncSession,
    live: Incident | None,
    event_id: uuid.UUID,
    occurred: datetime,
    now: datetime,
    service_id: uuid.UUID,
    key: str,
) -> IntakeResult:
    if live is None:
        resolved = (
            await session.execute(
                select(Incident.id)
                .where(
                    Incident.service_id == service_id,
                    Incident.provider_incident_key == key,
                    Incident.state == IncidentState.RESOLVED.value,
                )
                .order_by(Incident.opened_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if resolved is not None:
            # The provider closing an incident the referee already resolved: it belongs to
            # that lifecycle. Left orphaned, the next incident for the key would adopt it.
            await _link(session, event_id, resolved)
            return IntakeResult("duplicate", incident_id=resolved, detail="closed after resolve")
        # Close before open: keep it for the open to adopt.
        return IntakeResult("orphan_close", detail="no live incident for this key yet")

    await _link(session, event_id, live.id)
    details: dict[str, Any] = {"closed_at": occurred.isoformat()}
    if live.closed_signal_at is None:
        await session.execute(
            update(Incident)
            .where(Incident.id == live.id)
            .values(
                closed_signal_at=max(occurred, live.opened_at),
                version=Incident.version + 1,
                updated_at=now,
            )
        )
    job_id = None
    state = IncidentState(live.state)
    # The alert closing is a signal to check, never proof of recovery.
    if state in (IncidentState.AWAITING_APPROVAL, IncidentState.ESCALATED):
        # A proposal still waiting for a human is moot once the alert clears: verify
        # instead of rolling back something that may have recovered on its own.
        pending = (
            (
                await session.execute(
                    select(Action.id).where(
                        Action.incident_id == live.id, Action.state == ActionState.PROPOSED.value
                    )
                )
            )
            .scalars()
            .all()
        )
        for action_id in pending:
            await transition_action(
                session,
                action_id,
                expected=ActionState.PROPOSED,
                new=ActionState.STALE,
                now=now,
                error="alert closed before approval",
            )
            details.setdefault("stale_actions", []).append(str(action_id))
        await transition_incident(
            session, live.id, expected=state, new=IncidentState.VERIFYING, now=now
        )
        job_id = await jobs.enqueue(
            session,
            type="verify",
            aggregate_id=live.id,
            dedup_key=verify_dedup_key(live.id, f"close-{event_id}"),
            payload={"action_id": None, "observe_from": occurred.isoformat()},
            now=now,
        )
        details["moved_to"] = IncidentState.VERIFYING.value
    await audit(
        session,
        incident_id=live.id,
        actor="pubsub",
        event_type="alert_closed",
        now=now,
        details=details,
    )
    return IntakeResult("updated", incident_id=live.id, job_id=job_id)


async def _insert_event(
    session: AsyncSession,
    message_id: str,
    key: str,
    event_type: str,
    occurred: datetime | None,
    payload: dict[str, Any],
    service_id: uuid.UUID | None,
) -> uuid.UUID | None:
    stmt = (
        insert(AlertEvent)
        .values(
            id=uuid.uuid4(),
            provider=PROVIDER,
            message_id=message_id,
            provider_incident_key=key,
            event_type=event_type,
            occurred_at=occurred,
            payload=sanitize(payload),
            service_id=service_id,
        )
        .on_conflict_do_nothing(index_elements=["provider", "message_id"])
        .returning(AlertEvent.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _link(session: AsyncSession, event_id: uuid.UUID, incident_id: uuid.UUID) -> None:
    await session.execute(
        update(AlertEvent).where(AlertEvent.id == event_id).values(incident_id=incident_id)
    )
