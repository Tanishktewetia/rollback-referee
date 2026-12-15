import asyncio
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_db import jobs
from rr_db.engine import transaction
from rr_db.models import Job
from rr_domain.ports import FakeClock

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]


async def _enqueue(sessions: Sessions, clock: FakeClock, key: str = "k1") -> uuid.UUID | None:
    async with transaction(sessions) as s:
        return await jobs.enqueue(
            s, type="investigate", aggregate_id=uuid.uuid4(), dedup_key=key, now=clock.now()
        )


async def test_dedup_key_makes_enqueue_idempotent(sessions: Sessions, clock: FakeClock) -> None:
    first = await _enqueue(sessions, clock)
    second = await _enqueue(sessions, clock)
    assert first is not None
    assert second is None
    async with sessions() as s:
        assert len((await s.execute(select(Job))).scalars().all()) == 1


async def test_claim_sets_lease_and_bumps_token(sessions: Sessions, clock: FakeClock) -> None:
    await _enqueue(sessions, clock)
    async with transaction(sessions) as s:
        job = await jobs.claim(s, types=["investigate"], owner="w1", now=clock.now(), lease_s=60)
    assert job is not None
    assert job.fencing_token == 1
    assert job.attempts == 1
    async with transaction(sessions) as s:
        assert await jobs.claim(s, types=["investigate"], owner="w2", now=clock.now()) is None


async def test_claim_ignores_other_types_and_future_jobs(
    sessions: Sessions, clock: FakeClock
) -> None:
    async with transaction(sessions) as s:
        await jobs.enqueue(
            s,
            type="verify",
            aggregate_id=uuid.uuid4(),
            dedup_key="later",
            now=clock.now(),
            run_at=clock.now() + timedelta(minutes=1),
        )
    async with transaction(sessions) as s:
        assert await jobs.claim(s, types=["investigate"], owner="w", now=clock.now()) is None
        assert await jobs.claim(s, types=["verify"], owner="w", now=clock.now()) is None
    clock.advance(minutes=2)
    async with transaction(sessions) as s:
        assert await jobs.claim(s, types=["verify"], owner="w", now=clock.now()) is not None


async def test_concurrent_claims_never_share_a_job(sessions: Sessions, clock: FakeClock) -> None:
    for i in range(20):
        await _enqueue(sessions, clock, key=f"k{i}")

    async def worker(name: str) -> list[uuid.UUID]:
        got: list[uuid.UUID] = []
        while True:
            async with transaction(sessions) as s:
                job = await jobs.claim(s, types=["investigate"], owner=name, now=clock.now())
            if job is None:
                return got
            got.append(job.id)

    results = await asyncio.gather(*(worker(f"w{i}") for i in range(5)))
    claimed = [j for r in results for j in r]
    assert len(claimed) == 20
    assert len(set(claimed)) == 20


async def test_expired_lease_is_fenced_out(sessions: Sessions, clock: FakeClock) -> None:
    """A paused worker wakes after its lease expired and tries to commit: it must lose."""
    await _enqueue(sessions, clock)
    async with transaction(sessions) as s:
        slow = await jobs.claim(s, types=["investigate"], owner="slow", now=clock.now(), lease_s=30)
    assert slow is not None

    clock.advance(seconds=31)
    async with transaction(sessions) as s:
        assert await jobs.reclaim_expired(s, clock.now()) == [slow.id]
    async with transaction(sessions) as s:
        fast = await jobs.claim(s, types=["investigate"], owner="fast", now=clock.now())
    assert fast is not None
    assert fast.fencing_token == slow.fencing_token + 1

    with pytest.raises(jobs.LeaseLost):
        async with transaction(sessions) as s:
            await jobs.complete(s, slow, clock.now())

    async with transaction(sessions) as s:
        await jobs.complete(s, fast, clock.now())
    async with sessions() as s:
        row = (await s.execute(select(Job))).scalar_one()
        assert row.status == "done"
        assert row.lease_owner == "fast"


async def test_fail_backs_off_then_gives_up(sessions: Sessions, clock: FakeClock) -> None:
    async with transaction(sessions) as s:
        await jobs.enqueue(
            s,
            type="investigate",
            aggregate_id=uuid.uuid4(),
            dedup_key="f",
            now=clock.now(),
            max_attempts=2,
        )
    async with transaction(sessions) as s:
        job = await jobs.claim(s, types=["investigate"], owner="w", now=clock.now())
        assert job is not None
    async with transaction(sessions) as s:
        assert await jobs.fail(s, job, clock.now(), "boom") is False
    async with transaction(sessions) as s:
        assert await jobs.claim(s, types=["investigate"], owner="w", now=clock.now()) is None
    clock.advance(seconds=10)
    async with transaction(sessions) as s:
        job = await jobs.claim(s, types=["investigate"], owner="w", now=clock.now())
        assert job is not None
    async with transaction(sessions) as s:
        assert await jobs.fail(s, job, clock.now(), "boom again") is True
    async with sessions() as s:
        row = (await s.execute(select(Job))).scalar_one()
        assert (row.status, row.last_error) == ("failed", "boom again")


async def test_reschedule_does_not_count_an_attempt(sessions: Sessions, clock: FakeClock) -> None:
    await _enqueue(sessions, clock)
    async with transaction(sessions) as s:
        job = await jobs.claim(s, types=["investigate"], owner="w", now=clock.now())
        assert job is not None
    async with transaction(sessions) as s:
        await jobs.reschedule(s, job, clock.now(), clock.now() + timedelta(minutes=1))
    async with sessions() as s:
        row = (await s.execute(select(Job))).scalar_one()
        assert (row.status, row.attempts) == ("pending", 0)


async def test_claim_specific_job_id(sessions: Sessions, clock: FakeClock) -> None:
    await _enqueue(sessions, clock, key="a")
    async with transaction(sessions) as s:
        b = await jobs.enqueue(
            s, type="investigate", aggregate_id=uuid.uuid4(), dedup_key="b", now=clock.now()
        )
    async with transaction(sessions) as s:
        job = await jobs.claim(s, types=["investigate"], owner="w", now=clock.now(), job_id=b)
    assert job is not None
    assert job.id == b


async def test_audit_and_evidence_are_insert_only(sessions: Sessions) -> None:
    async with transaction(sessions) as s:
        await s.execute(
            text(
                "INSERT INTO audit_events (id, actor, event_type, details, at) "
                "VALUES (gen_random_uuid(), 'test', 'x', '{}', now())"
            )
        )
    for stmt in ("UPDATE audit_events SET actor = 'evil'", "DELETE FROM audit_events"):
        with pytest.raises(DBAPIError, match="insert-only"):
            async with transaction(sessions) as s:
                await s.execute(text(stmt))
