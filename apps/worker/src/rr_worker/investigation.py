"""The investigation job: claim, collect, persist evidence, run the agent, route.

Transaction boundaries follow the job queue's rules. Each commit starts with
``jobs.fence``, so a worker whose lease expired can't write over the attempt that
replaced it. The slow parts (telemetry reads, the model call) run outside any
transaction. A crashed attempt is safe to repeat: the investigation row is keyed by
``(incident_id, attempt)`` and evidence rows by ``(investigation_id, evidence_key)``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_common.logging import bind_context, get_logger
from rr_common.settings import Settings
from rr_db import jobs
from rr_db.engine import transaction
from rr_db.models import Evidence, Incident, Investigation, Service
from rr_db.repositories import Conflict, audit, service_ref, transition_incident
from rr_domain.ports import Clock, RunbookPort, TelemetryPort
from rr_domain.schemas import Symptom
from rr_domain.states import IncidentState
from rr_worker.agent.adapters import InvestigatorModel
from rr_worker.agent.agent import AgentOutcome, run_agent
from rr_worker.evidence import INGESTION_LAG, Collected, collect, evidence_sha256
from rr_worker.routing import route_after_investigation

log = get_logger(__name__)


class TelemetryFactory(Protocol):
    def __call__(self, incident: Incident, applied_at: datetime | None = None) -> TelemetryPort: ...


@dataclass
class WorkerDeps:
    settings: Settings
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock
    telemetry: TelemetryFactory
    runbooks: RunbookPort
    model: InvestigatorModel

    def prompt(self) -> str:
        path = Path(self.settings.prompts_dir) / f"{self.settings.prompt_version}.md"
        return path.read_text()


START_FROM = (IncidentState.OPEN, IncidentState.ESCALATED, IncidentState.INVESTIGATING)


async def run_investigation(deps: WorkerDeps, job: jobs.ClaimedJob) -> None:
    incident_id = job.aggregate_id
    attempt = int(job.payload.get("attempt", 1))
    now = deps.clock.now()
    bind_context(incident_id=incident_id, job_id=job.id)

    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        incident = await s.get(Incident, incident_id, with_for_update=True)
        if incident is None or IncidentState(incident.state) not in START_FROM:
            await jobs.complete(s, job, now)
            log.info("investigation_skipped", state=incident.state if incident else None)
            return
        ready_at = incident.opened_at + INGESTION_LAG
        if now < ready_at:
            # Metrics are only trusted up to now - INGESTION_LAG. Until that cutoff reaches
            # the alert's start, the window cannot contain the minutes that fired the alert
            # (a fast alert would otherwise be investigated on pre-incident data only).
            await jobs.reschedule(s, job, now, ready_at)
            if job.attempts <= 1:
                await audit(
                    s,
                    incident_id=incident.id,
                    actor="worker",
                    event_type="investigation_waiting_for_data",
                    now=now,
                    details={"ready_at": ready_at.isoformat(), "attempt": attempt},
                    correlation_id=str(job.id),
                )
            log.info("investigation_deferred", ready_at=ready_at.isoformat())
            return
        service = await s.get(Service, incident.service_id)
        assert service is not None
        if incident.state != IncidentState.INVESTIGATING.value:
            await transition_incident(
                s,
                incident.id,
                expected=IncidentState(incident.state),
                new=IncidentState.INVESTIGATING,
                now=now,
            )
        inv = await _get_or_create_investigation(s, incident.id, attempt, now, deps.settings)
        await audit(
            s,
            incident_id=incident.id,
            actor="worker",
            event_type="investigation_started",
            now=now,
            details={"investigation_id": str(inv.id), "attempt": attempt},
            correlation_id=str(job.id),
        )
        cutoff = inv.cutoff_at or now - INGESTION_LAG
        t0, fixture, symptom = incident.opened_at, incident.telemetry_source, incident.symptom
        ref = service_ref(service)
        inv_id = inv.id
    bind_context(investigation_id=inv_id)

    collected = await collect(
        deps.telemetry(incident),
        deps.runbooks,
        ref,
        t0=t0,
        cutoff=cutoff,
        symptom=_symptom(symptom),
    )

    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        await _store_evidence(s, inv_id, collected)

    outcome = await run_agent(deps.model, deps.prompt(), collected, fixture)

    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        done_at = deps.clock.now()
        stored = await s.get(Investigation, inv_id, with_for_update=True)
        assert stored is not None
        _record_outcome(stored, collected, outcome, done_at)
        await audit(
            s,
            incident_id=incident_id,
            actor="worker",
            event_type="investigation_completed",
            now=done_at,
            details={
                "investigation_id": str(inv_id),
                "outcome": outcome.report.outcome.value,
                "source": outcome.source,
                "top_cause": (top.cause.value if (top := outcome.report.top()) else None),
                "model_id": outcome.model_id,
                "cost_usd": outcome.usage.cost_usd,
            },
            correlation_id=str(job.id),
        )
        try:
            await route_after_investigation(
                s, incident_id, stored, collected, deps.settings, done_at
            )
        except Conflict:
            # Someone moved the incident while we worked (an operator, a close alert).
            # The report is kept; the incident keeps its newer state.
            log.info("route_skipped_incident_moved")
        await jobs.complete(s, job, done_at)
    log.info(
        "investigation_done",
        outcome=outcome.report.outcome.value,
        source=outcome.source,
        latency_ms=outcome.latency_ms,
    )


def _symptom(value: str) -> Symptom:
    try:
        return Symptom(value)
    except ValueError:
        return Symptom.FIVE_XX_SPIKE


async def _get_or_create_investigation(
    s: AsyncSession, incident_id: uuid.UUID, attempt: int, now: datetime, settings: Settings
) -> Investigation:
    await s.execute(
        insert(Investigation)
        .values(
            id=uuid.uuid4(),
            incident_id=incident_id,
            attempt=attempt,
            cutoff_at=now - INGESTION_LAG,
            status="running",
            prompt_version=settings.prompt_version,
            started_at=now,
        )
        .on_conflict_do_nothing(index_elements=["incident_id", "attempt"])
    )
    inv = (
        await s.execute(
            select(Investigation).where(
                Investigation.incident_id == incident_id, Investigation.attempt == attempt
            )
        )
    ).scalar_one()
    if inv.status == "pending":  # pre-created by an operator's rerun request
        inv.status = "running"
        inv.started_at = now
        inv.cutoff_at = now - INGESTION_LAG
        inv.prompt_version = settings.prompt_version
    return inv


async def _store_evidence(s: AsyncSession, investigation_id: uuid.UUID, c: Collected) -> None:
    rows: list[dict[str, Any]] = [
        {
            "id": uuid.uuid4(),
            "investigation_id": investigation_id,
            "evidence_key": item.id,
            "kind": item.kind,
            "window_start": item.window_start,
            "window_end": item.window_end,
            "revision": item.revision,
            "observations": item.observations,
            "source_locator": item.source_locator,
            "sha256": evidence_sha256(item),
        }
        for item in c.items
    ]
    if rows:
        await s.execute(
            insert(Evidence)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["investigation_id", "evidence_key"])
        )


def _record_outcome(
    inv: Investigation, c: Collected, outcome: AgentOutcome, done_at: datetime
) -> None:
    inv.status = "completed"
    inv.report = outcome.report.model_dump(mode="json")
    inv.report_source = outcome.source
    inv.features = c.features.to_json()
    inv.model_id = outcome.model_id
    inv.tool_calls = outcome.tool_calls
    inv.validation_errors = [*outcome.validation_errors] + (
        [f"model_error: {outcome.model_error}"] if outcome.model_error else []
    )
    inv.unsupported_claims_before_validation = outcome.unsupported_claims_before_validation
    inv.input_tokens = outcome.usage.input_tokens
    inv.output_tokens = outcome.usage.output_tokens
    inv.cost_usd = Decimal(str(outcome.usage.cost_usd))
    inv.finished_at = done_at
    if inv.started_at is not None:
        inv.latency_ms = int((done_at - inv.started_at).total_seconds() * 1000)
