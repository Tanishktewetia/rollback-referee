"""A Postgres job queue: ``SELECT … FOR UPDATE SKIP LOCKED``, leases and fencing tokens.

Lifecycle of one attempt:

1. ``claim`` (short transaction) picks a due job nobody holds, sets a lease, increments
   the fencing token and the attempt counter, and returns the token to the caller.
2. The caller does the slow external work outside any transaction.
3. The caller commits its results in one transaction that first calls ``fence`` with
   its token. ``fence`` locks the job row and fails if the token changed, so a worker
   whose lease expired (and whose job was reclaimed) can't overwrite a newer attempt.

A lease alone is not enough: a paused worker doesn't know its lease ran out. The token
makes the database, not the worker, decide whose write wins.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from rr_db.models import Job


class LeaseLost(RuntimeError):
    """The job was reclaimed by someone else; this worker's results must be dropped."""


@dataclass(frozen=True)
class ClaimedJob:
    id: uuid.UUID
    type: str
    aggregate_id: uuid.UUID
    payload: dict[str, Any]
    fencing_token: int
    attempts: int
    max_attempts: int


async def enqueue(
    session: AsyncSession,
    *,
    type: str,
    aggregate_id: uuid.UUID,
    dedup_key: str,
    now: datetime,
    payload: dict[str, Any] | None = None,
    run_at: datetime | None = None,
    max_attempts: int = 5,
) -> uuid.UUID | None:
    """Insert a job unless one with ``dedup_key`` exists. Returns the new ID or None."""
    stmt = (
        insert(Job)
        .values(
            id=uuid.uuid4(),
            type=type,
            aggregate_id=aggregate_id,
            dedup_key=dedup_key,
            payload=payload or {},
            status="pending",
            next_run_at=run_at or now,
            max_attempts=max_attempts,
        )
        .on_conflict_do_nothing(index_elements=["dedup_key"])
        .returning(Job.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


_CLAIM_SQL = text(
    """
    UPDATE jobs SET
        status = 'running',
        lease_until = :now + make_interval(secs => :lease_s),
        lease_owner = :owner,
        fencing_token = fencing_token + 1,
        attempts = attempts + 1,
        updated_at = :now
    WHERE id = (
        SELECT id FROM jobs
        WHERE status = 'pending'
          AND next_run_at <= :now
          AND type = ANY(:types)
          AND (CAST(:job_id AS uuid) IS NULL OR id = CAST(:job_id AS uuid))
        ORDER BY next_run_at
        FOR UPDATE SKIP LOCKED
        LIMIT 1
    )
    RETURNING id, type, aggregate_id, payload, fencing_token, attempts, max_attempts
    """
)


async def claim(
    session: AsyncSession,
    *,
    types: list[str],
    owner: str,
    now: datetime,
    lease_s: int = 120,
    job_id: uuid.UUID | None = None,
) -> ClaimedJob | None:
    """Claim one due job (or the given ``job_id`` if it is due and free)."""
    row = (
        await session.execute(
            _CLAIM_SQL,
            {
                "now": now,
                "lease_s": lease_s,
                "owner": owner,
                "types": types,
                "job_id": str(job_id) if job_id else None,
            },
        )
    ).one_or_none()
    if row is None:
        return None
    return ClaimedJob(
        id=row.id,
        type=row.type,
        aggregate_id=row.aggregate_id,
        payload=row.payload,
        fencing_token=row.fencing_token,
        attempts=row.attempts,
        max_attempts=row.max_attempts,
    )


async def fence(session: AsyncSession, job: ClaimedJob) -> None:
    """Lock the job row and check this worker still owns it. Call first in the commit."""
    token = (
        await session.execute(
            select(Job.fencing_token)
            .where(Job.id == job.id, Job.status == "running")
            .with_for_update()
        )
    ).scalar_one_or_none()
    if token != job.fencing_token:
        raise LeaseLost(f"job {job.id}: token {job.fencing_token} superseded by {token}")


async def complete(session: AsyncSession, job: ClaimedJob, now: datetime) -> None:
    await fence(session, job)
    await session.execute(
        update(Job)
        .where(Job.id == job.id, Job.fencing_token == job.fencing_token)
        .values(status="done", lease_until=None, last_error=None, updated_at=now)
    )


async def reschedule(
    session: AsyncSession, job: ClaimedJob, now: datetime, run_at: datetime
) -> None:
    """Put the job back for later without counting it as a failure (polling jobs)."""
    await fence(session, job)
    await session.execute(
        update(Job)
        .where(Job.id == job.id, Job.fencing_token == job.fencing_token)
        .values(
            status="pending",
            lease_until=None,
            next_run_at=run_at,
            attempts=Job.attempts - 1,
            updated_at=now,
        )
    )


def backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(300, 5 * 2 ** max(0, attempts - 1)))


async def fail(session: AsyncSession, job: ClaimedJob, now: datetime, error: str) -> bool:
    """Record a failed attempt. Returns True if the job is now permanently failed."""
    await fence(session, job)
    final = job.attempts >= job.max_attempts
    await session.execute(
        update(Job)
        .where(Job.id == job.id, Job.fencing_token == job.fencing_token)
        .values(
            status="failed" if final else "pending",
            lease_until=None,
            next_run_at=now + backoff(job.attempts),
            last_error=error[:4000],
            updated_at=now,
        )
    )
    return final


@dataclass(frozen=True)
class ExhaustedJob:
    id: uuid.UUID
    type: str
    aggregate_id: uuid.UUID
    attempts: int


async def fail_exhausted_leases(session: AsyncSession, now: datetime) -> list[ExhaustedJob]:
    """Fail jobs whose lease ran out on their last allowed attempt.

    A handler that outlives its lease every time, or a worker killed on every attempt,
    never reaches ``fail``; without this the sweep would hand the job back forever.
    """
    rows = await session.execute(
        update(Job)
        .where(Job.status == "running", Job.lease_until < now, Job.attempts >= Job.max_attempts)
        .values(
            status="failed",
            lease_until=None,
            last_error="lease expired on the final attempt",
            updated_at=now,
        )
        .returning(Job.id, Job.type, Job.aggregate_id, Job.attempts)
    )
    return [ExhaustedJob(r.id, r.type, r.aggregate_id, r.attempts) for r in rows]


async def reclaim_expired(session: AsyncSession, now: datetime) -> list[uuid.UUID]:
    """Return jobs whose lease ran out to the queue. The next claim bumps the token."""
    rows = await session.execute(
        update(Job)
        .where(Job.status == "running", Job.lease_until < now)
        .values(status="pending", lease_until=None, next_run_at=now, updated_at=now)
        .returning(Job.id)
    )
    return list(rows.scalars())


async def due_job_ids(session: AsyncSession, now: datetime, limit: int = 100) -> list[Job]:
    rows = await session.execute(
        select(Job)
        .where(Job.status == "pending", Job.next_run_at <= now)
        .order_by(Job.next_run_at)
        .limit(limit)
    )
    return list(rows.scalars())
