from datetime import timedelta

import pytest
from sqlalchemy import select

from rr_db.models import Action, AuditEvent, Evidence, Incident, Investigation, Job
from rr_db.runner import run_one
from rr_domain.ports import FakeClock
from rr_worker.investigation import WorkerDeps
from rr_worker.main import HANDLERS
from tests.flows import post_fixture_alert

pytestmark = pytest.mark.integration


async def _run(deps: WorkerDeps, clock: FakeClock, name: str) -> tuple[Incident, Investigation]:
    await post_fixture_alert(deps, name)
    clock.advance(minutes=5)
    assert await run_one(deps, HANDLERS)
    async with deps.sessions() as s:
        incident = (await s.execute(select(Incident))).scalar_one()
        inv = (await s.execute(select(Investigation))).scalar_one()
    return incident, inv


async def test_demo_a_report_names_the_new_revision(deps: WorkerDeps, clock: FakeClock) -> None:
    incident, inv = await _run(deps, clock, "revision_regression_01")
    assert inv.status == "completed"
    assert inv.report_source == "model"
    assert inv.model_id == "replay:gpt-5.6-luna"
    assert inv.report is not None
    assert inv.report["suspect_revision"] == "checkout-00042-vop"
    assert inv.report["hypotheses"][0]["cause"] == "revision_regression"
    assert inv.unsupported_claims_before_validation == 0
    assert float(inv.cost_usd) > 0
    assert incident.state == "AWAITING_APPROVAL"
    assert inv.policy_outcome == "eligible" and inv.policy_reasons == []
    async with deps.sessions() as s:
        action = (await s.execute(select(Action))).scalar_one()
        expire = (await s.execute(select(Job).where(Job.type == "expire_action"))).scalar_one()
    assert action.state == "PROPOSED"
    assert action.target_revision == "checkout-00041-kel"
    assert {t["revision"]: t["percent"] for t in action.after_traffic} == {
        "checkout-00041-kel": 100,
        "checkout-00042-vop": 0,
    }
    assert action.expires_at == clock.now() + timedelta(minutes=10)
    assert expire.next_run_at == action.expires_at


async def test_demo_b_is_blocked_with_reasons(deps: WorkerDeps, clock: FakeClock) -> None:
    incident, inv = await _run(deps, clock, "shared_dependency_01")
    assert inv.policy_outcome == "blocked"
    assert incident.state == "ESCALATED"
    assert incident.escalation_reason
    assert "top hypothesis is shared_dependency" in incident.escalation_reason
    assert "errors rose on every serving revision" in incident.escalation_reason
    async with deps.sessions() as s:
        assert (await s.execute(select(Action))).first() is None


async def test_every_cited_id_opens_a_stored_row(deps: WorkerDeps, clock: FakeClock) -> None:
    """Phase 2 gate: every evidence ID in the report resolves to a stored row."""
    for name in ("revision_regression_01", "shared_dependency_01"):
        async with deps.sessions() as s, s.begin():
            from sqlalchemy import text

            await s.execute(
                text(
                    "TRUNCATE audit_events, evidence, investigations, alert_events, "
                    "incidents, jobs CASCADE"
                )
            )
        _, inv = await _run(deps, clock, name)
        assert inv.report is not None
        cited = {
            eid
            for h in inv.report["hypotheses"]
            for eid in h["supporting_evidence_ids"] + h["contradicting_evidence_ids"]
        }
        async with deps.sessions() as s:
            stored = set(
                (
                    await s.execute(
                        select(Evidence.evidence_key).where(Evidence.investigation_id == inv.id)
                    )
                ).scalars()
            )
        assert cited, name
        assert cited <= stored, (name, cited - stored)


async def test_demo_b_report_blames_the_shared_dependency(
    deps: WorkerDeps, clock: FakeClock
) -> None:
    _, inv = await _run(deps, clock, "shared_dependency_01")
    assert inv.report is not None
    assert inv.report["hypotheses"][0]["cause"] == "shared_dependency"
    assert inv.report["suspect_revision"] is None


async def test_rerun_after_crash_reuses_the_rows(deps: WorkerDeps, clock: FakeClock) -> None:
    """A second claim of the same job (after a lease expiry) doesn't duplicate anything."""
    await post_fixture_alert(deps, "revision_regression_01")
    clock.advance(minutes=5)
    async with deps.sessions() as s, s.begin():
        await s.execute(
            Job.__table__.update().values(status="pending")  # simulate a reclaimed lease
        )
    assert await run_one(deps, HANDLERS)
    async with deps.sessions() as s, s.begin():
        await s.execute(Job.__table__.update().values(status="pending"))
        await s.execute(Incident.__table__.update().values(state="INVESTIGATING"))
    assert await run_one(deps, HANDLERS)
    async with deps.sessions() as s:
        assert len((await s.execute(select(Investigation))).scalars().all()) == 1
        keys = (await s.execute(select(Evidence.evidence_key))).scalars().all()
    assert len(keys) == len(set(keys))


async def test_alert_closed_before_report_goes_to_verifying(
    deps: WorkerDeps, clock: FakeClock
) -> None:
    await post_fixture_alert(deps, "revision_regression_01")
    await post_fixture_alert(deps, "revision_regression_01", message_id="m-close", state="closed")
    clock.advance(minutes=5)
    assert await run_one(deps, HANDLERS)
    async with deps.sessions() as s:
        incident = (await s.execute(select(Incident))).scalar_one()
        jobs = sorted((await s.execute(select(Job.type))).scalars().all())
        events = (await s.execute(select(AuditEvent.event_type))).scalars().all()
    assert incident.state == "VERIFYING"
    assert jobs == ["investigate", "verify"]
    assert "verification_requested" in events


async def test_model_failure_still_produces_a_report(deps: WorkerDeps, clock: FakeClock) -> None:
    from rr_worker.agent.adapters import ReplayModel

    deps.model = ReplayModel("fixtures", "investigator_v999")  # no recording -> ModelError
    _, inv = await _run(deps, clock, "shared_dependency_01")
    assert inv.report_source == "fallback"
    assert inv.validation_errors and "model_error" in inv.validation_errors[-1]
    assert inv.report is not None
    assert inv.report["hypotheses"][0]["cause"] == "shared_dependency"


async def test_waits_until_the_cutoff_reaches_the_alert(deps: WorkerDeps, clock: FakeClock) -> None:
    """Found by the simulation lab: an alert that fires fast must not be investigated on
    data that ends before it started. The job waits until now - 3 min >= alert start."""
    await post_fixture_alert(deps, "revision_regression_01")
    opened = clock.now()
    assert await run_one(deps, HANDLERS)  # claimed at once, deferred
    async with deps.sessions() as s:
        incident = (await s.execute(select(Incident))).scalar_one()
        job = (await s.execute(select(Job).where(Job.type == "investigate"))).scalar_one()
        events = (await s.execute(select(AuditEvent.event_type))).scalars().all()
        assert (await s.execute(select(Investigation))).first() is None
    assert incident.state == "OPEN"
    assert job.status == "pending" and job.attempts == 0
    assert job.next_run_at == opened + timedelta(minutes=3)
    assert "investigation_waiting_for_data" in events

    clock.advance(minutes=2)
    assert not await run_one(deps, HANDLERS)  # not due yet
    clock.advance(minutes=1)
    assert await run_one(deps, HANDLERS)
    async with deps.sessions() as s:
        inv = (await s.execute(select(Investigation))).scalar_one()
    assert inv.status == "completed"
    assert inv.cutoff_at is not None and inv.cutoff_at >= opened


async def test_poison_investigation_escalates_from_open(
    deps: WorkerDeps, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An investigation that crashes before it can leave OPEN used to fail its job for good
    while the incident sat OPEN forever: OPEN -> ESCALATED was not a legal move."""
    from rr_worker import main as worker_main

    async def poison(deps: WorkerDeps, job: object) -> None:
        raise RuntimeError("crashes before the incident leaves OPEN")

    monkeypatch.setitem(worker_main.HANDLERS, "investigate", poison)
    await post_fixture_alert(deps, "revision_regression_01")
    for _ in range(5):
        clock.advance(minutes=6)
        assert await run_one(deps, worker_main.HANDLERS)
    async with deps.sessions() as s:
        incident = (await s.execute(select(Incident))).scalar_one()
        job = (await s.execute(select(Job).where(Job.type == "investigate"))).scalar_one()
        events = (await s.execute(select(AuditEvent.event_type))).scalars().all()
    assert job.status == "failed"
    assert incident.state == "ESCALATED"
    assert "investigate job failed after 5 attempts" in (incident.escalation_reason or "")
    assert events.count("incident_escalated") == 1
