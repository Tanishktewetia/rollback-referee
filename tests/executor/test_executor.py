"""The executor against the fake Run Admin: apply, stale, unknown, reconcile, retry."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from rr_db.models import Action, AuditEvent, Incident, Job
from rr_db.repositories import service_ref
from rr_db.runner import run_one
from rr_domain.ports import FakeClock, Operation, RunAdminTimeout
from rr_executor.executor import ExecutorDeps, split
from rr_executor.main import HANDLERS
from rr_executor.run_admin import RunAdminFactory
from rr_telemetry.fake_run_admin import FakeRunAdmin
from rr_worker.investigation import WorkerDeps
from tests.flows import approve, investigate, post_fixture_alert, proposal

pytestmark = pytest.mark.integration


async def _state(deps: WorkerDeps, action_id: object) -> tuple[Action, Incident, list[str]]:
    async with deps.sessions() as s:
        a = await s.get(Action, action_id)
        assert a is not None
        inc = await s.get(Incident, a.incident_id)
        assert inc is not None
        jobs = (await s.execute(select(Job.type).order_by(Job.created_at))).scalars().all()
    return a, inc, list(jobs)


def _fake(executor: ExecutorDeps, a: Action, inc: Incident) -> FakeRunAdmin:
    factory = executor.run_admin
    assert isinstance(factory, RunAdminFactory)
    return factory._fakes[str(inc.id)]


async def test_approved_rollback_is_applied_and_verified(
    deps: WorkerDeps, executor: ExecutorDeps
) -> None:
    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)
    assert await run_one(executor, HANDLERS)
    a, inc, jobs = await _state(deps, a.id)
    assert a.state == "APPLIED" and a.applied_at is not None and a.provider_operation
    assert inc.state == "VERIFYING"
    assert jobs[-1] == "verify"
    fake = _fake(executor, a, inc)
    async with deps.sessions() as s:
        from rr_db.models import Service

        svc = await s.get(Service, a.service_id)
    snap = await fake.get_service(service_ref(svc))  # type: ignore[arg-type]
    assert split(snap.traffic) == {"checkout-00041-kel": 100}
    assert fake.calls[:2] == ["get_service", "update_traffic"]


async def test_concurrent_deploy_makes_the_action_stale(
    deps: WorkerDeps, executor: ExecutorDeps, clock: FakeClock
) -> None:
    a = await proposal(deps, await investigate(deps, "concurrent_change_01"))
    clock.advance(minutes=3)  # past the bundle's deploy at +7
    await approve(deps, a)
    assert await run_one(executor, HANDLERS)
    a, inc, _ = await _state(deps, a.id)
    assert a.state == "STALE" and "service changed since the proposal" in (a.error or "")
    assert inc.state == "ESCALATED"
    assert "update_traffic" not in _fake(executor, a, inc).calls


async def test_timeout_after_success_reconciles_to_applied(
    deps: WorkerDeps, executor: ExecutorDeps, clock: FakeClock
) -> None:
    a = await proposal(deps, await investigate(deps, "concurrent_change_05"))
    await approve(deps, a)
    assert await run_one(executor, HANDLERS)
    a, inc, jobs = await _state(deps, a.id)
    assert a.state == "UNKNOWN" and jobs[-1] == "reconcile"
    assert not await run_one(executor, HANDLERS)  # reconcile is scheduled 30 s out
    clock.advance(seconds=30)
    assert await run_one(executor, HANDLERS)
    a, inc, jobs = await _state(deps, a.id)
    assert a.state == "APPLIED" and not a.retried and inc.state == "VERIFYING"
    assert _fake(executor, a, inc).calls.count("update_traffic") == 1  # never re-sent
    assert jobs[-1] == "verify"


async def test_timeout_before_success_retries_once(
    deps: WorkerDeps, executor: ExecutorDeps, clock: FakeClock
) -> None:
    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)
    async with deps.sessions() as s:
        inc = await s.get(Incident, a.incident_id)
        from rr_db.models import Service

        svc = await s.get(Service, a.service_id)
    assert inc is not None and svc is not None
    fake = executor.run_admin(inc, svc)
    assert isinstance(fake, FakeRunAdmin)
    real = fake.update_traffic
    calls = {"n": 0}

    async def flaky(*args: object, **kw: object) -> Operation:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RunAdminTimeout("connection reset before the write landed")
        return await real(*args, **kw)  # type: ignore[arg-type]

    fake.update_traffic = flaky  # type: ignore[method-assign]
    assert await run_one(executor, HANDLERS)
    clock.advance(seconds=30)
    assert await run_one(executor, HANDLERS)
    a, inc, _ = await _state(deps, a.id)
    assert a.state == "APPLIED" and a.retried and calls["n"] == 2
    async with deps.sessions() as s:
        events = (await s.execute(select(AuditEvent.event_type))).scalars().all()
    assert "execution_retried" in events


async def test_failed_operation_escalates(deps: WorkerDeps, executor: ExecutorDeps) -> None:
    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)
    async with deps.sessions() as s:
        inc = await s.get(Incident, a.incident_id)
        from rr_db.models import Service

        svc = await s.get(Service, a.service_id)
    fake = executor.run_admin(inc, svc)  # type: ignore[arg-type]
    assert isinstance(fake, FakeRunAdmin)

    async def failing(name: str, timeout_s: float) -> Operation:
        return Operation(name=name, done=True, error="revision checkout-00041-kel not ready")

    real = fake.update_traffic

    async def pending(*args: object, **kw: object) -> Operation:
        op = await real(*args, **kw)  # type: ignore[arg-type]
        return Operation(name=op.name, done=False)

    fake.update_traffic = pending  # type: ignore[method-assign]
    fake.wait_operation = failing  # type: ignore[method-assign]
    assert await run_one(executor, HANDLERS)
    a, inc, _ = await _state(deps, a.id)
    assert a.state == "FAILED" and "not ready" in (a.error or "")
    assert inc.state == "ESCALATED"


async def test_alert_closing_before_approval_stales_the_proposal(deps: WorkerDeps) -> None:
    inc = await investigate(deps, "concurrent_change_03")
    a = await proposal(deps, inc)
    await post_fixture_alert(deps, "concurrent_change_03", message_id="close", state="closed")
    a, inc, jobs = await _state(deps, a.id)
    assert a.state == "STALE" and a.error == "alert closed before approval"
    assert inc.state == "VERIFYING" and jobs[-1] == "verify"


async def test_approved_but_incident_moved_on_is_not_executed(
    deps: WorkerDeps, executor: ExecutorDeps
) -> None:
    inc = await investigate(deps, "revision_regression_01")
    a = await proposal(deps, inc)
    await approve(deps, a)
    await post_fixture_alert(deps, "revision_regression_01", message_id="close", state="closed")
    assert await run_one(executor, HANDLERS)
    a, inc, _ = await _state(deps, a.id)
    assert a.state == "STALE" and "incident moved to VERIFYING" in (a.error or "")
    assert inc.state == "VERIFYING"  # verification settles it, not the executor


@pytest.mark.parametrize("interruption", ["before_write", "after_write", "lost_lease", "retry"])
async def test_interrupted_execution_reconciles_once(
    deps: WorkerDeps,
    executor: ExecutorDeps,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    interruption: str,
) -> None:
    from rr_api.sweep import sweep
    from rr_domain.ports import ServiceRef
    from rr_domain.schemas import TrafficTarget

    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)
    original = FakeRunAdmin.update_traffic
    attempts = 0

    async def interrupted(
        admin: FakeRunAdmin, ref: ServiceRef, traffic: list[TrafficTarget], etag: str
    ) -> Operation:
        nonlocal attempts
        attempts += 1
        if interruption == "before_write" and attempts == 1:
            raise RuntimeError("process interrupted before write")
        if interruption == "retry" and attempts == 1:
            raise RunAdminTimeout("initial attempt timed out before write")
        op = await original(admin, ref, traffic, etag)
        if interruption == "lost_lease":
            clock.advance(seconds=executor.settings.job_lease_s + 1)
            assert (await sweep(deps.sessions, clock.now())).reclaimed == 1
            return op
        raise RuntimeError("response lost after write")

    with monkeypatch.context() as patch:
        patch.setattr(FakeRunAdmin, "update_traffic", interrupted)
        assert await run_one(executor, HANDLERS)
        if interruption == "retry":
            clock.advance(seconds=30)
            assert await run_one(executor, HANDLERS)

    action, incident, _ = await _state(deps, a.id)
    assert action.state == "EXECUTING" and incident.state == "REMEDIATING"
    clock.advance(seconds=5)
    assert await run_one(executor, HANDLERS)
    action, _, queued = await _state(deps, a.id)
    assert action.state == "UNKNOWN" and queued[-1] == "reconcile"
    clock.advance(seconds=30)
    assert await run_one(executor, HANDLERS)
    action, incident, queued = await _state(deps, a.id)
    assert action.state == "APPLIED" and incident.state == "VERIFYING"
    assert queued.count("verify") == 1
    assert _fake(executor, action, incident).calls.count("update_traffic") == 1


async def test_reconcile_waits_for_inflight_operation(
    deps: WorkerDeps, executor: ExecutorDeps, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rr_domain.ports import ServiceRef
    from rr_domain.schemas import TrafficTarget

    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)
    original = FakeRunAdmin.update_traffic

    async def pending(
        admin: FakeRunAdmin, ref: ServiceRef, traffic: list[TrafficTarget], etag: str
    ) -> Operation:
        op = await original(admin, ref, traffic, etag)
        admin.operations[op.name] = Operation(name=op.name, done=False)
        return admin.operations[op.name]

    monkeypatch.setattr(FakeRunAdmin, "update_traffic", pending)
    assert await run_one(executor, HANDLERS)
    clock.advance(seconds=30)
    assert await run_one(executor, HANDLERS)
    action, incident, _ = await _state(deps, a.id)
    assert action.state == "UNKNOWN" and action.provider_operation
    admin = _fake(executor, action, incident)
    name = action.provider_operation
    admin.operations[name] = Operation(name=name, done=True)
    clock.advance(seconds=30)
    assert await run_one(executor, HANDLERS)
    action, incident, _ = await _state(deps, a.id)
    assert action.state == "APPLIED" and incident.state == "VERIFYING"
    assert admin.calls.count("update_traffic") == 1


@pytest.mark.parametrize("lookup", ["garbage_collected", "not_found_error"])
async def test_a_vanished_operation_does_not_hide_an_applied_rollback(
    deps: WorkerDeps,
    executor: ExecutorDeps,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    lookup: str,
) -> None:
    """EC-EXE-014: the operation record is gone by reconcile time (Cloud Run garbage-
    collects them; GCP answers NotFound). The live split is the evidence that counts."""
    from rr_domain.ports import RunAdminError, ServiceRef
    from rr_domain.schemas import TrafficTarget

    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)
    original = FakeRunAdmin.update_traffic

    async def pending(
        admin: FakeRunAdmin, ref: ServiceRef, traffic: list[TrafficTarget], etag: str
    ) -> Operation:
        op = await original(admin, ref, traffic, etag)
        admin.operations[op.name] = Operation(name=op.name, done=False)
        return admin.operations[op.name]

    monkeypatch.setattr(FakeRunAdmin, "update_traffic", pending)
    assert await run_one(executor, HANDLERS)
    action, incident, _ = await _state(deps, a.id)
    assert action.state == "UNKNOWN" and action.provider_operation
    admin = _fake(executor, action, incident)
    admin.operations.clear()
    if lookup == "not_found_error":

        async def not_found(admin: FakeRunAdmin, name: str) -> Operation:
            raise RunAdminError(f"404 operation {name} not found")

        monkeypatch.setattr(FakeRunAdmin, "get_operation", not_found)
    clock.advance(seconds=30)
    assert await run_one(executor, HANDLERS)
    action, incident, jobs = await _state(deps, a.id)
    assert action.state == "APPLIED" and incident.state == "VERIFYING"
    assert jobs[-1] == "verify"
    assert admin.calls.count("update_traffic") == 1


async def test_unconfirmable_rollback_escalates_and_is_never_retried_after(
    deps: WorkerDeps, executor: ExecutorDeps, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Provider reads keep failing after an ambiguous write: a human must be told, and
    once they are, the executor records what happened but writes nothing more."""
    from rr_api.sweep import sweep
    from rr_domain.ports import RunAdminError, ServiceRef, ServiceSnapshot
    from rr_domain.schemas import TrafficTarget

    a = await proposal(deps, await investigate(deps, "revision_regression_01"))
    await approve(deps, a)

    async def lost(
        admin: FakeRunAdmin, ref: ServiceRef, traffic: list[TrafficTarget], etag: str
    ) -> Operation:
        admin.calls.append("update_traffic")
        raise RunAdminTimeout("no reply, and nothing was written")

    async def unreadable(admin: FakeRunAdmin, ref: ServiceRef) -> ServiceSnapshot:
        raise RunAdminError("reads failing")

    monkeypatch.setattr(FakeRunAdmin, "update_traffic", lost)
    assert await run_one(executor, HANDLERS)  # execute: ambiguous write -> UNKNOWN
    with monkeypatch.context() as patch:
        patch.setattr(FakeRunAdmin, "get_service", unreadable)
        clock.advance(seconds=30)
        assert await run_one(executor, HANDLERS)  # reconcile: cannot read
        action, incident, _ = await _state(deps, a.id)
        assert action.state == "UNKNOWN" and incident.state == "REMEDIATING"
        for _ in range(5):  # the sweep keeps asking for another look
            clock.advance(minutes=3)
            await sweep(deps.sessions, clock.now())
            while await run_one(executor, HANDLERS):
                pass
        action, incident, _ = await _state(deps, a.id)
        assert action.state == "UNKNOWN"
        assert incident.state == "ESCALATED"
        assert "cannot confirm" in (incident.escalation_reason or "")

    # Reads recover and show the write never landed: record it, don't retry it.
    clock.advance(minutes=3)
    await sweep(deps.sessions, clock.now())
    while await run_one(executor, HANDLERS):
        pass
    action, incident, _ = await _state(deps, a.id)
    assert action.state == "FAILED" and incident.state == "ESCALATED"
    assert _fake(executor, action, incident).calls.count("update_traffic") == 1
    async with deps.sessions() as s:
        events = (
            await s.scalars(
                select(AuditEvent.event_type).where(AuditEvent.incident_id == incident.id)
            )
        ).all()
    assert events.count("action_unconfirmed") == 1
