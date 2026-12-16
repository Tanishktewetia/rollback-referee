"""The verify job: watch checkout after a change (or after the alert closed) and decide.

Runs once a minute until the recovery policy returns a final outcome. Each tick reads
the request series and probe results from ``observe_from`` up to now, evaluates the
policy, and stores the windows on one ``verification_runs`` row. It never reads the
investigation's report.

- recovered                  -> incident RESOLVED
- recovery_failed            -> ESCALATED, with the windows attached
- inconclusive_low_traffic   -> ESCALATED, "cannot confirm"
- telemetry_unavailable      -> ESCALATED
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from rr_common.logging import bind_context, get_logger
from rr_db import jobs
from rr_db.engine import transaction
from rr_db.models import Action, Incident, Service, VerificationRun
from rr_db.repositories import Conflict, audit, service_ref, transition_incident
from rr_domain.ports import TelemetryError
from rr_domain.recovery import RECOVERY_POLICIES, RecoveryResult, Window, evaluate_recovery
from rr_domain.schemas import ProbeResult, RevisionSeries
from rr_domain.states import IncidentState
from rr_worker.investigation import WorkerDeps

log = get_logger(__name__)

TICK = timedelta(minutes=1)
READ_TIMEOUT_S = 10.0


async def run_verification(deps: WorkerDeps, job: jobs.ClaimedJob) -> None:
    incident_id = job.aggregate_id
    action_id = uuid.UUID(job.payload["action_id"]) if job.payload.get("action_id") else None
    observe_from = datetime.fromisoformat(job.payload["observe_from"])
    cfg = RECOVERY_POLICIES.get(deps.settings.recovery_policy_version, RECOVERY_POLICIES["v1"])
    bind_context(incident_id=incident_id, job_id=job.id)
    now = deps.clock.now()

    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        incident = await s.get(Incident, incident_id)
        if incident is None or incident.state != IncidentState.VERIFYING.value:
            await jobs.complete(s, job, now)
            return
        service = await s.get(Service, incident.service_id)
        assert service is not None
        applied_at = None
        if action_id is not None:
            action = await s.get(Action, action_id)
            applied_at = action.applied_at if action else None
        run = (
            await s.execute(
                select(VerificationRun).where(
                    VerificationRun.incident_id == incident_id,
                    VerificationRun.observe_from == observe_from,
                )
            )
        ).scalar_one_or_none()
        if run is None:
            run = VerificationRun(
                id=uuid.uuid4(),
                incident_id=incident_id,
                action_id=action_id,
                policy_version=cfg.version,
                observe_from=observe_from,
                deadline_at=cfg.deadline(observe_from),
                started_at=now,
            )
            s.add(run)
            await audit(
                s,
                incident_id=incident_id,
                actor="verifier",
                event_type="verification_started",
                now=now,
                details={
                    "observe_from": observe_from.isoformat(),
                    "deadline_at": run.deadline_at.isoformat(),
                    "action_id": str(action_id) if action_id else None,
                    "policy_version": cfg.version,
                },
            )
        run_id = run.id
        # The last read's windows: a window counts toward a pass only once a read at
        # least a minute older returned the same counts (EC-POL-019).
        previous = [Window.from_json(w) for w in run.windows or []]
        telemetry = deps.telemetry(incident, applied_at)
        ref = service_ref(service)

    series: list[RevisionSeries] | None = None
    probes: list[ProbeResult] | None = None
    error: str | None = None
    try:
        series = await asyncio.wait_for(
            telemetry.request_series(ref, observe_from - TICK, now), READ_TIMEOUT_S
        )
        probes = await asyncio.wait_for(
            telemetry.probe_results(ref, observe_from, now, None), READ_TIMEOUT_S
        )
    except (TelemetryError, TimeoutError) as exc:
        error = str(exc)

    result = evaluate_recovery(
        series=series,
        probes=probes,
        observe_from=observe_from,
        now=now,
        telemetry_error=error,
        config=cfg,
        previous=previous,
    )

    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        run = await s.get(VerificationRun, run_id, with_for_update=True)
        assert run is not None
        seen = len(run.windows or [])
        if error is None and series is not None:
            # A failed read keeps the last good windows, so it doesn't reset confirmation.
            run.windows = [w.to_json() for w in result.windows]
        run.probe_results = [p.model_dump(mode="json") for p in (probes or [])][-20:]
        run.reasons = result.reasons
        run.outcome = result.outcome
        if len(result.windows) > seen and result.windows:
            w = result.windows[-1]
            await audit(
                s,
                incident_id=incident_id,
                actor="verifier",
                event_type="verification_window",
                now=now,
                details={**w.to_json(), "outcome_so_far": result.outcome},
            )
        if not result.final:
            await jobs.reschedule(s, job, now, now + TICK)
            return
        run.finished_at = now
        await _settle(s, incident_id, result, now)
        await jobs.complete(s, job, now)
    log.info("verification_done", outcome=result.outcome)


async def _settle(
    s: AsyncSession, incident_id: uuid.UUID, result: RecoveryResult, now: datetime
) -> None:
    if result.outcome == "recovered":
        new = IncidentState.RESOLVED
        fields: dict[str, Any] = {"resolved_at": now}
        event = "incident_resolved"
    else:
        label = {
            "recovery_failed": "recovery failed",
            "inconclusive_low_traffic": "cannot confirm: not enough traffic",
            "telemetry_unavailable": "cannot confirm: telemetry unavailable",
        }[result.outcome]
        new = IncidentState.ESCALATED
        fields = {"escalation_reason": f"{label} ({'; '.join(result.reasons)})"}
        event = "incident_escalated"
    try:
        await transition_incident(
            s, incident_id, expected=IncidentState.VERIFYING, new=new, now=now, **fields
        )
    except Conflict:
        return
    await audit(
        s,
        incident_id=incident_id,
        actor="verifier",
        event_type="verification_completed",
        now=now,
        details={"outcome": result.outcome, "reasons": result.reasons},
    )
    await audit(
        s,
        incident_id=incident_id,
        actor="verifier",
        event_type=event,
        now=now,
        details={"reason": fields.get("escalation_reason", "recovery policy passed")},
    )
