"""The sweep, run every minute by Cloud Scheduler: the safety net under every job.

1. Return jobs whose lease expired to the queue (a worker died mid-job); one whose lease
   ran out on its last allowed attempt fails instead, and its incident is escalated.
2. Expire proposals past their 10 minutes (in case the expiry job was lost).
3. Queue reconciliation for UNKNOWN actions older than 2 minutes.
4. With Cloud Tasks, dispatch every due job.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from sqlalchemy import String, cast, exists, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_api.dispatch import CloudTasksDispatcher
from rr_db import jobs
from rr_db.actions import expire_action
from rr_db.engine import transaction
from rr_db.models import Action, Job
from rr_db.runner import escalate_failed_job
from rr_domain.states import ActionState

UNKNOWN_AFTER = timedelta(minutes=2)


@dataclass
class SweepResult:
    failed: int = 0
    reclaimed: int = 0
    expired: int = 0
    reconciles_queued: int = 0
    dispatched: int = 0

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


async def sweep(
    sessions: async_sessionmaker[AsyncSession],
    now: datetime,
    dispatcher: CloudTasksDispatcher | None = None,
) -> SweepResult:
    out = SweepResult()
    async with transaction(sessions) as s:
        # Multiple local replicas may start together. Serialize the check and enqueue
        # across sweep minutes as well as within the same deduplication window.
        if not await s.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext('rr.sweep'))")):
            return out
        for job in await jobs.fail_exhausted_leases(s, now):
            await escalate_failed_job(
                s, job.type, job.aggregate_id, job.attempts, "lease expired", now, actor="sweep"
            )
            out.failed += 1
        out.reclaimed = len(await jobs.reclaim_expired(s, now))
        overdue = (
            (
                await s.execute(
                    select(Action.id).where(
                        Action.state == ActionState.PROPOSED.value, Action.expires_at <= now
                    )
                )
            )
            .scalars()
            .all()
        )
        for action_id in overdue:
            out.expired += int(await expire_action(s, action_id, now))
        unknown = (
            (
                await s.execute(
                    select(Action).where(
                        Action.state == ActionState.UNKNOWN.value,
                        Action.updated_at <= now - UNKNOWN_AFTER,
                        ~exists().where(
                            Job.type == "reconcile",
                            Job.aggregate_id == Action.incident_id,
                            Job.payload["action_id"].as_string() == cast(Action.id, String),
                            Job.status.in_(["pending", "running"]),
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        for a in unknown:
            # One reconcile per action per sweep minute at most; dedup makes repeats no-ops.
            minute = now.replace(second=0, microsecond=0).isoformat()
            if await jobs.enqueue(
                s,
                type="reconcile",
                aggregate_id=a.incident_id,
                dedup_key=f"reconcile:{a.id}:sweep-{minute}",
                payload={"action_id": str(a.id)},
                now=now,
            ):
                out.reconciles_queued += 1
        due = await jobs.due_job_ids(s, now) if dispatcher is not None else []
    if dispatcher is not None:
        out.dispatched = await dispatcher.dispatch(due, now)
    return out
