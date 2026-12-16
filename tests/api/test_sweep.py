"""The sweep: leases, overdue proposals, stuck UNKNOWN actions, Cloud Tasks dispatch."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from rr_api.dispatch import CloudTasksDispatcher
from rr_api.sweep import sweep
from rr_db import jobs
from rr_db.engine import transaction
from rr_db.models import Action, Job
from rr_domain.ports import FakeClock
from rr_worker.investigation import WorkerDeps
from tests.factories import settings_for
from tests.flows import approve, investigate, proposal

pytestmark = pytest.mark.integration


class FakeTasks:
    def __init__(self) -> None:
        self.tasks: list[Any] = []

    async def create_task(self, *, parent: str, task: Any) -> Any:
        from google.api_core import exceptions as gexc

        if any(t.name == task.name for t in self.tasks):
            raise gexc.AlreadyExists("task exists")
        self.tasks.append(task)
        return task


async def test_reclaims_expired_leases(deps: WorkerDeps, clock: FakeClock) -> None:
    from rr_api.intake import process_push  # noqa: F401  (ensures app modules import)

    async with transaction(deps.sessions) as s:
        import uuid

        await jobs.enqueue(
            s, type="verify", aggregate_id=uuid.uuid4(), dedup_key="x", payload={}, now=clock.now()
        )
        claimed = await jobs.claim(s, types=["verify"], owner="dead", now=clock.now(), lease_s=60)
    assert claimed is not None
    clock.advance(minutes=2)
    r = await sweep(deps.sessions, clock.now())
    assert r.reclaimed == 1
    async with deps.sessions() as s:
        assert (await s.get(Job, claimed.id)).status == "pending"  # type: ignore[union-attr]


async def test_expires_overdue_proposals(deps: WorkerDeps, clock: FakeClock) -> None:
    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    clock.advance(minutes=11)
    r = await sweep(deps.sessions, clock.now())
    assert r.expired == 1
    async with deps.sessions() as s:
        assert (await s.get(Action, a.id)).state == "EXPIRED"  # type: ignore[union-attr]
    assert (await sweep(deps.sessions, clock.now())).expired == 0  # idempotent


async def test_queues_reconcile_for_stuck_unknown_actions(
    deps: WorkerDeps, clock: FakeClock
) -> None:
    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)
    async with transaction(deps.sessions) as s:
        await s.execute(
            update(Action).where(Action.id == a.id).values(state="UNKNOWN", updated_at=clock.now())
        )
    assert (await sweep(deps.sessions, clock.now())).reconciles_queued == 0  # too recent
    clock.advance(minutes=3)
    assert (await sweep(deps.sessions, clock.now())).reconciles_queued == 1
    assert (await sweep(deps.sessions, clock.now())).reconciles_queued == 0  # same minute
    async with deps.sessions() as s:
        types = (await s.execute(select(Job.type))).scalars().all()
    assert "reconcile" in types


async def test_dispatches_due_jobs_to_the_right_service_once(
    deps: WorkerDeps, clock: FakeClock, database_url: str
) -> None:
    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)
    settings = settings_for(
        database_url,
        job_dispatch="cloud_tasks",
        cloud_tasks_queue="projects/p/locations/l/queues/rr-jobs",
        tasks_service_account="tasks@p.iam.gserviceaccount.com",
        worker_url="https://worker.example",
        executor_url="https://executor.example/",
    )
    fake = FakeTasks()
    d = CloudTasksDispatcher(settings, fake)
    r1 = await sweep(deps.sessions, clock.now(), d)
    r2 = await sweep(deps.sessions, clock.now(), d)
    assert r1.dispatched >= 1 and r2.dispatched == 0
    urls = {t.http_request.url for t in fake.tasks}
    assert any(u.startswith("https://executor.example/internal/jobs/") for u in urls)
    t = next(t for t in fake.tasks if "executor" in t.http_request.url)
    assert t.http_request.oidc_token.audience == "https://executor.example"
    assert t.http_request.oidc_token.service_account_email == "tasks@p.iam.gserviceaccount.com"


async def test_poll_mode_dispatches_nothing(deps: WorkerDeps, clock: FakeClock) -> None:
    fake = FakeTasks()
    await investigate(deps, "revision_regression_01")
    r = await sweep(
        deps.sessions, clock.now() + timedelta(minutes=1), CloudTasksDispatcher(deps.settings, fake)
    )
    assert r.dispatched == 0 and fake.tasks == []


async def test_sweep_does_not_duplicate_a_pending_reconcile(
    deps: WorkerDeps, clock: FakeClock
) -> None:
    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)
    async with transaction(deps.sessions) as s:
        await s.execute(
            update(Action).where(Action.id == a.id).values(state="UNKNOWN", updated_at=clock.now())
        )
        await jobs.enqueue(
            s,
            type="reconcile",
            aggregate_id=a.incident_id,
            dedup_key=f"reconcile:{a.id}:1",
            payload={"action_id": str(a.id)},
            run_at=clock.now() + timedelta(seconds=210),
            now=clock.now(),
        )
    clock.advance(minutes=3)
    assert (await sweep(deps.sessions, clock.now())).reconciles_queued == 0
    clock.advance(minutes=1)
    async with transaction(deps.sessions) as s:
        job = await jobs.claim(s, types=["reconcile"], owner="executor", now=clock.now())
        assert job is not None
    assert (await sweep(deps.sessions, clock.now())).reconciles_queued == 0
    async with transaction(deps.sessions) as s:
        await jobs.complete(s, job, clock.now())
    assert (await sweep(deps.sessions, clock.now())).reconciles_queued == 1


@pytest.mark.parametrize("mode", ["poll", "cloud_tasks"])
async def test_local_api_recovers_expired_lease_only_in_poll_mode(
    deps: WorkerDeps, clock: FakeClock, mode: str
) -> None:
    import asyncio
    import uuid

    from rr_api.main import create_app

    async with transaction(deps.sessions) as s:
        await jobs.enqueue(
            s, type="verify", aggregate_id=uuid.uuid4(), dedup_key="lost", now=clock.now()
        )
        claimed = await jobs.claim(s, types=["verify"], owner="dead", now=clock.now(), lease_s=60)
    assert claimed
    clock.advance(minutes=2)
    settings = settings_for(deps.settings.database_url, app_env="local", job_dispatch=mode)
    app = create_app(settings, clock)
    async with app.router.lifespan_context(app):
        if mode == "poll":
            async with asyncio.timeout(3):
                while True:
                    async with deps.sessions() as s:
                        job = await s.get(Job, claimed.id)
                        if job and job.status == "pending":
                            break
                    await asyncio.sleep(0.02)
        else:
            await asyncio.sleep(0.1)
            async with deps.sessions() as s:
                job = await s.get(Job, claimed.id)
                assert job and job.status == "running"


async def test_a_job_that_never_finishes_its_lease_fails_and_escalates(
    deps: WorkerDeps, clock: FakeClock
) -> None:
    """EC-OPS-009: a handler that outlives its lease every time (or a worker killed on
    every attempt) was re-queued forever, past max_attempts, with nobody told."""
    from rr_db.models import AuditEvent, Incident
    from tests.flows import post_fixture_alert

    await post_fixture_alert(deps, "revision_regression_01")
    clock.advance(minutes=5)
    for _ in range(5):
        async with transaction(deps.sessions) as s:
            job = await jobs.claim(
                s, types=["investigate"], owner="slow", now=clock.now(), lease_s=60
            )
        assert job is not None
        clock.advance(minutes=2)
        await sweep(deps.sessions, clock.now())
    async with deps.sessions() as s:
        row = (await s.execute(select(Job).where(Job.type == "investigate"))).scalar_one()
        incident = (await s.execute(select(Incident))).scalar_one()
        events = (await s.execute(select(AuditEvent.event_type))).scalars().all()
    assert row.status == "failed" and "lease" in (row.last_error or "")
    assert incident.state == "ESCALATED"
    assert "investigate job failed after 5 attempts" in (incident.escalation_reason or "")
    assert events.count("incident_escalated") == 1


async def test_a_job_whose_task_was_lost_is_dispatched_again_next_minute(
    deps: WorkerDeps, clock: FakeClock, database_url: str
) -> None:
    """EC-JOB-018: Cloud Tasks keeps a used task name for about an hour. If the queue
    gave up on a task (worker down for its three attempts), the job stayed pending and
    every sweep rebuilt the same name and got AlreadyExists."""
    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)
    settings = settings_for(
        database_url,
        job_dispatch="cloud_tasks",
        cloud_tasks_queue="projects/p/locations/l/queues/rr-jobs",
        tasks_service_account="tasks@p.iam.gserviceaccount.com",
        worker_url="https://worker.example",
        executor_url="https://executor.example",
    )
    fake = FakeTasks()
    d = CloudTasksDispatcher(settings, fake)
    first = await sweep(deps.sessions, clock.now(), d)
    assert first.dispatched >= 1
    clock.advance(minutes=1)  # the task was dropped; the job is still pending
    again = await sweep(deps.sessions, clock.now(), d)
    assert again.dispatched == first.dispatched
