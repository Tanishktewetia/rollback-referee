"""Claim jobs and dispatch them: a poll loop locally, one job per request on Cloud Run.

A handler that raises gets its attempt recorded with backoff; once a job runs out of
attempts the incident is escalated so a human sees it. A ``LeaseLost`` means another
attempt owns the job now, so this one just stops.
"""

from __future__ import annotations

import asyncio
import os
import socket
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_common.logging import clear_context, get_logger
from rr_common.settings import Settings
from rr_db import jobs
from rr_db.engine import transaction
from rr_db.models import Incident
from rr_db.repositories import Conflict, audit, transition_incident
from rr_domain.ports import Clock
from rr_domain.states import IllegalTransition, IncidentState

log = get_logger(__name__)


class RunnerDeps(Protocol):
    settings: Settings
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock


Handler = Callable[[Any, jobs.ClaimedJob], Awaitable[None]]

OWNER = f"{socket.gethostname()}:{os.getpid()}"


async def run_one(
    deps: RunnerDeps, handlers: dict[str, Handler], job_id: uuid.UUID | None = None
) -> bool:
    """Claim and run one due job. Returns False if there was nothing to do."""
    async with transaction(deps.sessions) as s:
        job = await jobs.claim(
            s,
            types=list(handlers),
            owner=OWNER,
            now=deps.clock.now(),
            lease_s=deps.settings.job_lease_s,
            job_id=job_id,
        )
    if job is None:
        return False
    try:
        await handlers[job.type](deps, job)
    except jobs.LeaseLost:
        log.warning("lease_lost", job_id=str(job.id))
    except Exception as exc:
        log.exception("job_failed", job_id=str(job.id), job_type=job.type)
        await _record_failure(deps, job, exc)
    finally:
        clear_context("incident_id", "investigation_id", "job_id", "action_id")
    return True


async def _record_failure(deps: RunnerDeps, job: jobs.ClaimedJob, exc: Exception) -> None:
    now = deps.clock.now()
    try:
        async with transaction(deps.sessions) as s:
            final = await jobs.fail(s, job, now, f"{type(exc).__name__}: {exc}")
            if final:
                await _escalate_after_failure(s, job, now, exc)
    except jobs.LeaseLost:
        pass


async def _escalate_after_failure(
    s: AsyncSession, job: jobs.ClaimedJob, now: datetime, exc: Exception
) -> None:
    await escalate_failed_job(s, job.type, job.aggregate_id, job.attempts, type(exc).__name__, now)


async def escalate_failed_job(
    s: AsyncSession,
    job_type: str,
    incident_id: uuid.UUID,
    attempts: int,
    cause: str,
    now: datetime,
    actor: str = "worker",
) -> None:
    """Hand the incident to a human once one of its jobs has failed for good."""
    incident = await s.get(Incident, incident_id)
    if incident is None or incident.state in (
        IncidentState.RESOLVED.value,
        IncidentState.ESCALATED.value,
    ):
        return
    reason = f"{job_type} job failed after {attempts} attempts: {cause}"
    try:
        await transition_incident(
            s,
            incident.id,
            expected=IncidentState(incident.state),
            new=IncidentState.ESCALATED,
            now=now,
            escalation_reason=reason,
        )
    except (Conflict, IllegalTransition):
        return
    await audit(
        s,
        incident_id=incident.id,
        actor=actor,
        event_type="incident_escalated",
        now=now,
        details={"reason": reason},
    )


async def poll_forever(deps: RunnerDeps, handlers: dict[str, Handler]) -> None:
    log.info("poll_loop_started", types=list(handlers), owner=OWNER)
    while True:
        try:
            worked = await run_one(deps, handlers)
        except Exception:
            log.exception("poll_iteration_failed")
            worked = False
        if not worked:
            await asyncio.sleep(deps.settings.poll_interval_s)
