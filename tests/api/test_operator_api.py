"""Operator routes end to end: alert -> worker -> proposal -> API decision."""

from __future__ import annotations

import errno
import socket
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from rr_api.auth import mint_dev_token
from rr_api.main import create_app
from rr_db.engine import transaction
from rr_db.models import Action, AuditEvent, Decision, Incident, Investigation, Job, Operator
from rr_db.runner import run_one
from rr_domain.ports import FakeClock
from rr_worker.investigation import WorkerDeps
from rr_worker.main import HANDLERS
from tests.flows import post_fixture_alert

pytestmark = pytest.mark.integration


@pytest.fixture
async def api(deps: WorkerDeps, clock: FakeClock) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(deps.settings, clock=clock)
    app.state.sessions = deps.sessions
    async with transaction(deps.sessions) as s:
        import uuid

        for sub, role in (("op-1", "operator"), ("view-1", "viewer")):
            s.add(Operator(id=uuid.uuid4(), subject=sub, email=f"{sub}@example.com", role=role))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def auth(deps: WorkerDeps, clock: FakeClock, sub: str = "op-1") -> dict[str, str]:
    # Real time: the token's exp is checked against the wall clock, not the fake one.
    now = datetime.now(UTC)
    tok = mint_dev_token(deps.settings, sub, f"{sub}@example.com", now, timedelta(hours=1))
    return {"Authorization": f"Bearer {tok}"}


async def investigate(deps: WorkerDeps, clock: FakeClock, fixture: str, key: str) -> Incident:
    await post_fixture_alert(deps, fixture, message_id=key)
    clock.advance(minutes=5)
    while await run_one(deps, {"investigate": HANDLERS["investigate"]}):
        pass
    async with deps.sessions() as s:
        return (
            await s.execute(select(Incident).where(Incident.telemetry_source == fixture))
        ).scalar_one()


async def proposal(deps: WorkerDeps, incident: Incident) -> Action:
    async with deps.sessions() as s:
        return (
            await s.execute(select(Action).where(Action.incident_id == incident.id))
        ).scalar_one()


def body(a: Action, decision: str = "approve", **kw: Any) -> dict[str, Any]:
    return {
        "decision": decision,
        "proposal_hash": a.proposal_hash,
        "expected_version": a.version,
        "reason": "looks right",
        **kw,
    }


async def test_auth_and_roles(api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock) -> None:
    assert (await api.get("/v1/incidents")).status_code == 401
    bad = {"Authorization": "Bearer not-a-jwt"}
    assert (await api.get("/v1/incidents", headers=bad)).status_code == 401
    stranger = auth(deps, clock, "nobody")
    assert (await api.get("/v1/incidents", headers=stranger)).status_code == 403
    viewer = auth(deps, clock, "view-1")
    assert (await api.get("/v1/incidents", headers=viewer)).status_code == 200
    inc = await investigate(deps, clock, "revision_regression_01", "a")
    a = await proposal(deps, inc)
    r = await api.post(f"/v1/actions/{a.id}/decision", json=body(a), headers=viewer)
    assert r.status_code == 403


async def test_approve_is_atomic_and_idempotent(
    api: httpx.AsyncClient,
    deps: WorkerDeps,
    clock: FakeClock,
) -> None:
    inc = await investigate(deps, clock, "revision_regression_01", "a")
    a = await proposal(deps, inc)
    h = auth(deps, clock)
    r = await api.post(f"/v1/actions/{a.id}/decision", json=body(a), headers=h)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["action_state"] == "APPROVED" and out["actor"] == "operator:op-1@example.com"
    again = await api.post(f"/v1/actions/{a.id}/decision", json=body(a), headers=h)
    assert again.status_code == 200 and again.json()["decided_at"] == out["decided_at"]
    flip = await api.post(f"/v1/actions/{a.id}/decision", json=body(a, "reject"), headers=h)
    assert flip.status_code == 409
    async with deps.sessions() as s:
        assert len((await s.execute(select(Decision))).scalars().all()) == 1
        job = (await s.execute(select(Job).where(Job.type == "execute"))).scalar_one()
        events = (await s.execute(select(AuditEvent.event_type))).scalars().all()
    assert job.payload["action_id"] == str(a.id)
    assert "action_approved" in events
    async with deps.sessions() as s:
        approved = (
            await s.execute(select(AuditEvent).where(AuditEvent.event_type == "action_approved"))
        ).scalar_one()
    assert approved.details["reason"] == "looks right"  # the why is in the audit log


@pytest.mark.parametrize(
    "change",
    [{"proposal_hash": "0" * 64}, {"expected_version": 99}],
)
async def test_mismatch_is_409(
    api: httpx.AsyncClient,
    deps: WorkerDeps,
    clock: FakeClock,
    change: dict[str, Any],
) -> None:
    a = await proposal(deps, await investigate(deps, clock, "revision_regression_01", "a"))
    r = await api.post(
        f"/v1/actions/{a.id}/decision", json=body(a, **change), headers=auth(deps, clock)
    )
    assert r.status_code == 409
    async with deps.sessions() as s:
        assert (await s.get(Action, a.id)).state == "PROPOSED"  # type: ignore[union-attr]


async def test_expired_is_409_and_marks_expired(
    api: httpx.AsyncClient,
    deps: WorkerDeps,
    clock: FakeClock,
) -> None:
    inc = await investigate(deps, clock, "revision_regression_01", "a")
    a = await proposal(deps, inc)
    clock.advance(minutes=11)
    r = await api.post(f"/v1/actions/{a.id}/decision", json=body(a), headers=auth(deps, clock))
    assert r.status_code == 409 and "expired" in r.text
    async with deps.sessions() as s:
        assert (await s.get(Action, a.id)).state == "EXPIRED"  # type: ignore[union-attr]
        assert (await s.get(Incident, inc.id)).state == "ESCALATED"  # type: ignore[union-attr]


async def test_expiry_job_expires_an_undecided_proposal(deps: WorkerDeps, clock: FakeClock) -> None:
    inc = await investigate(deps, clock, "revision_regression_01", "a")
    clock.advance(minutes=10)
    assert await run_one(deps, HANDLERS)
    async with deps.sessions() as s:
        action = (await s.execute(select(Action))).scalar_one()
        incident = await s.get(Incident, inc.id)
    assert action.state == "EXPIRED"
    assert (
        incident is not None and incident.escalation_reason == "proposal expired without a decision"
    )


async def test_reject_escalates_with_the_reason(
    api: httpx.AsyncClient,
    deps: WorkerDeps,
    clock: FakeClock,
) -> None:
    inc = await investigate(deps, clock, "revision_regression_01", "a")
    a = await proposal(deps, inc)
    r = await api.post(
        f"/v1/actions/{a.id}/decision",
        json=body(a, "reject", reason="fix forward instead"),
        headers=auth(deps, clock),
    )
    assert r.status_code == 200 and r.json()["action_state"] == "REJECTED"
    async with deps.sessions() as s:
        incident = await s.get(Incident, inc.id)
    assert incident is not None and incident.state == "ESCALATED"
    assert (
        incident.escalation_reason == "rejected by operator:op-1@example.com: fix forward instead"
    )


async def test_second_rollback_for_the_service_waits_for_the_first(
    api: httpx.AsyncClient,
    deps: WorkerDeps,
    clock: FakeClock,
) -> None:
    a1 = await proposal(deps, await investigate(deps, clock, "revision_regression_01", "a"))
    a2 = await proposal(deps, await investigate(deps, clock, "revision_regression_02", "b"))
    h = auth(deps, clock)
    assert (
        await api.post(f"/v1/actions/{a1.id}/decision", json=body(a1), headers=h)
    ).status_code == 200
    r = await api.post(f"/v1/actions/{a2.id}/decision", json=body(a2), headers=h)
    assert r.status_code == 409 and "in flight" in r.text
    async with deps.sessions() as s:
        assert (await s.get(Action, a2.id)).state == "PROPOSED"  # type: ignore[union-attr]


async def test_reads_detail_timeline_evidence_report_and_pages(
    api: httpx.AsyncClient,
    deps: WorkerDeps,
    clock: FakeClock,
) -> None:
    inc_a = await investigate(deps, clock, "revision_regression_01", "a")
    await investigate(deps, clock, "shared_dependency_01", "b")
    h = auth(deps, clock, "view-1")

    page1 = (await api.get("/v1/incidents", params={"limit": 1}, headers=h)).json()
    page2 = (
        await api.get(
            "/v1/incidents", params={"limit": 1, "cursor": page1["next_cursor"]}, headers=h
        )
    ).json()
    assert len(page1["items"]) == 1 and len(page2["items"]) == 1
    assert page1["items"][0]["id"] != page2["items"][0]["id"] and page2["next_cursor"] is None
    filtered = (
        await api.get("/v1/incidents", params={"state": "AWAITING_APPROVAL"}, headers=h)
    ).json()
    assert [i["id"] for i in filtered["items"]] == [str(inc_a.id)]
    assert (await api.get("/v1/incidents", params={"cursor": "!!"}, headers=h)).status_code == 422

    d = (await api.get(f"/v1/incidents/{inc_a.id}", headers=h)).json()
    assert d["incident"]["state"] == "AWAITING_APPROVAL"
    assert d["investigation"]["policy"] == {"outcome": "eligible", "reasons": []}
    assert d["action"]["change"] == "checkout-00041-kel: 50% -> 100%, checkout-00042-vop: 50% -> 0%"

    timeline = (await api.get(f"/v1/incidents/{inc_a.id}/timeline", headers=h)).json()
    events = [e["event_type"] for e in timeline]
    assert events[0] == "incident_opened"
    assert events.index("policy_evaluated") < events.index("action_proposed")
    # The audit row keeps what every gate measured, through a real JSONB write.
    policy = next(e["details"] for e in timeline if e["event_type"] == "policy_evaluated")
    assert [c["gate"] for c in policy["checks"]] == policy["passed"]
    signal = {f["label"]: f for f in policy["checks"][3]["facts"]}
    # The previous revision had no errors: an infinite ratio, stored as text.
    assert signal["Suspect vs previous"] == {
        "label": "Suspect vs previous",
        "observed": "no errors before",
        "required": "5x+",
    }
    assert signal["Suspect error rate"]["observed"] == "17.66%"

    inv_id = d["investigation"]["id"]
    rows = (await api.get(f"/v1/investigations/{inv_id}/evidence", headers=h)).json()
    ids = {r["id"] for r in rows}
    cited = {
        e
        for hyp in d["investigation"]["report"]["hypotheses"]
        for e in hyp["supporting_evidence_ids"] + hyp["contradicting_evidence_ids"]
    }
    assert cited <= ids

    md = (await api.get(f"/v1/incidents/{inc_a.id}/report", headers=h)).text
    assert "Suspect revision: `checkout-00042-vop`" in md and "## Policy" in md

    import uuid

    missing = uuid.uuid4()
    assert (await api.get(f"/v1/incidents/{missing}", headers=h)).status_code == 404
    assert (await api.get(f"/v1/investigations/{missing}/evidence", headers=h)).status_code == 404


async def test_search_matches_text_and_id_and_treats_wildcards_literally(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock
) -> None:
    regression = await investigate(deps, clock, "revision_regression_01", "a")
    shared = await investigate(deps, clock, "shared_dependency_01", "b")
    h = auth(deps, clock, "view-1")

    async def ids(**params: str) -> set[str]:
        r = await api.get("/v1/incidents", params=params, headers=h)
        assert r.status_code == 200, r.text
        return {i["id"] for i in r.json()["items"]}

    both = {str(regression.id), str(shared.id)}
    assert await ids(q="CHECKOUT") == both  # service name, any case
    assert await ids(q=str(shared.id)[:8].upper()) == {str(shared.id)}  # id prefix
    assert await ids(q=shared.escalation_reason[:20]) == {str(shared.id)}
    assert await ids(q="5xx%spike") == set()  # % is a character, not a wildcard
    assert await ids(q="5xx_spike") == both
    assert await ids(q="   ") == both  # blank is no filter
    assert await ids(q="5xx", state="AWAITING_APPROVAL") == {str(regression.id)}
    too_long = await api.get("/v1/incidents", params={"q": "x" * 101}, headers=h)
    assert too_long.status_code == 422


async def test_rerun_needs_a_key_is_idempotent_and_runs(
    api: httpx.AsyncClient,
    deps: WorkerDeps,
    clock: FakeClock,
) -> None:
    inc_b = await investigate(deps, clock, "shared_dependency_01", "b")  # ESCALATED
    inc_a = await investigate(deps, clock, "revision_regression_01", "a")  # AWAITING_APPROVAL
    h = auth(deps, clock)
    url = f"/v1/incidents/{inc_b.id}/investigations"
    assert (await api.post(url, headers=h)).status_code == 422
    viewer = {**auth(deps, clock, "view-1"), "Idempotency-Key": "k1"}
    assert (await api.post(url, headers=viewer)).status_code == 403
    r1 = await api.post(url, headers={**h, "Idempotency-Key": "k1"})
    r2 = await api.post(url, headers={**h, "Idempotency-Key": "k1"})
    assert r1.status_code == r2.status_code == 202
    assert r1.json() == r2.json() and r1.json()["attempt"] == 2
    busy = await api.post(url, headers={**h, "Idempotency-Key": "k2"})
    assert busy.status_code == 409 and "running" in busy.text
    wrong_state = await api.post(
        f"/v1/incidents/{inc_a.id}/investigations", headers={**h, "Idempotency-Key": "k3"}
    )
    assert wrong_state.status_code == 409

    clock.advance(minutes=1)
    assert await run_one(deps, HANDLERS)
    async with deps.sessions() as s:
        inv = await s.get(Investigation, r1.json()["investigation_id"])
    assert inv is not None and inv.status == "completed" and inv.started_at is not None


@pytest.mark.parametrize("lost_as", ["failed", "done"])
async def test_rerun_is_not_blocked_by_a_job_that_will_never_finish(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock, lost_as: str
) -> None:
    """A rerun whose job dead-lettered ("failed") or was skipped because the alert closed
    first ("done") left its investigation pending forever, and every later rerun got 409."""
    from sqlalchemy import update

    from rr_db.models import Job

    inc = await investigate(deps, clock, "shared_dependency_01", "b")  # ESCALATED
    h = auth(deps, clock)
    url = f"/v1/incidents/{inc.id}/investigations"
    first = await api.post(url, headers={**h, "Idempotency-Key": "k1"})
    assert first.status_code == 202
    async with transaction(deps.sessions) as s:
        await s.execute(
            update(Job).where(Job.dedup_key == f"rerun:{inc.id}:k1").values(status=lost_as)
        )
    second = await api.post(url, headers={**h, "Idempotency-Key": "k2"})
    assert second.status_code == 202 and second.json()["attempt"] == 3
    async with deps.sessions() as s:
        stale = await s.get(Investigation, first.json()["investigation_id"])
    assert stale is not None and stale.status == "failed"


async def test_me_and_dev_session(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock
) -> None:
    viewer = auth(deps, clock, "view-1")
    me = await api.get("/v1/me", headers=viewer)
    assert me.json() == {"subject": "view-1", "email": "view-1@example.com", "role": "viewer"}
    r = await api.post("/v1/dev/session", json={"email": "Ada@Example.com", "role": "operator"})
    assert r.status_code == 200
    out = r.json()
    assert out["me"]["role"] == "operator" and out["me"]["subject"] == "dev:ada@example.com"
    who = await api.get("/v1/me", headers={"Authorization": f"Bearer {out['token']}"})
    assert who.json()["role"] == "operator"
    bad = await api.post("/v1/dev/session", json={"role": "admin"})
    assert bad.status_code == 422  # a dev session can't grant admin


async def test_dev_session_does_not_exist_outside_dev_auth(deps: WorkerDeps) -> None:
    from tests.factories import settings_for

    settings = settings_for(
        deps.settings.database_url,
        auth_mode="supabase",
        supabase_jwks_url="https://example.invalid/jwks.json",
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        assert (await c.post("/v1/dev/session", json={})).status_code == 404


async def test_detail_states_the_recovery_criteria(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock
) -> None:
    inc = await investigate(deps, clock, "revision_regression_01", "a")
    d = (await api.get(f"/v1/incidents/{inc.id}", headers=auth(deps, clock))).json()
    assert d["recovery_policy"] == {
        "version": "v1",
        "max_error_rate_pct": 1.0,
        "windows": 3,
        "min_requests": 100,
        "min_probe_streak": 3,
        "ingestion_lag_min": 3,
        "observation_min": 10,
    }


async def test_database_outage_is_503_not_500(deps: WorkerDeps, clock: FakeClock) -> None:
    """Found by the simulation lab's Postgres restart: a dropped or refused connection
    must read as "retry shortly", not as a server bug."""
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    dropped = OperationalError("SELECT 1", {}, Exception("connection was closed"))
    unresolvable = socket.gaierror(-2, "Name or service not known")
    # A blackholed Postgres: asyncpg's connect times out, or the route is gone (EC-API-031).
    connect_timeout = TimeoutError()
    unreachable = OSError(errno.EHOSTUNREACH, "No route to host")
    no_network = OSError(errno.ENETUNREACH, "Network is unreachable")
    for exc in (
        dropped,
        ConnectionRefusedError("refused"),
        unresolvable,
        PoolTimeout(),
        connect_timeout,
        unreachable,
        no_network,
    ):

        def down(exc: Exception = exc) -> Any:
            raise exc

        app = create_app(deps.settings, clock=clock)
        app.state.sessions = down
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.get("/v1/incidents", headers=auth(deps, clock, "view-1"))
        assert r.status_code == 503, type(exc).__name__
        assert r.headers["retry-after"] == "2"
        assert r.json() == {"detail": "database unavailable, retry shortly"}


async def test_a_local_os_error_is_still_a_server_error(deps: WorkerDeps, clock: FakeClock) -> None:
    """Only network failures mean "database unavailable"; a missing file is a bug."""

    def broken() -> Any:
        raise FileNotFoundError(errno.ENOENT, "prompts/investigator_v2.md")

    app = create_app(deps.settings, clock=clock)
    app.state.sessions = broken
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/v1/incidents", headers=auth(deps, clock, "view-1"))
    assert r.status_code == 500


async def test_pool_exhaustion_is_bounded_and_recovers(deps: WorkerDeps, clock: FakeClock) -> None:
    """A busy pool should give back pressure before the edge retries another replica."""
    import asyncio
    from contextlib import AsyncExitStack

    settings = deps.settings.model_copy(update={"sim_read_limits": True})
    app = create_app(settings, clock=clock)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        session = await client.post("/v1/dev/session", json={"role": "viewer"})
        headers = {"Authorization": f"Bearer {session.json()['token']}"}
        async with AsyncExitStack() as held:
            # Reserve the base pool and SQLAlchemy's ten overflow connections.
            for _ in range(deps.settings.db_pool_size + 10):
                await held.enter_async_context(app.state.engine.connect())
            async with asyncio.timeout(12):
                busy = await client.get("/v1/incidents", headers=headers)
            assert busy.status_code == 503 and busy.headers["retry-after"] == "2"
        assert (await client.get("/v1/incidents", headers=headers)).status_code == 200


async def test_read_limit_preserves_writes_health_and_releases_on_cancel() -> None:
    import asyncio

    from fastapi import FastAPI

    from rr_api.main import DashboardReadLimit

    app = FastAPI()
    app.add_middleware(DashboardReadLimit, limit=1, wait_s=0.05)
    started = asyncio.Event()
    finish = asyncio.Event()

    @app.get("/v1/incidents")
    async def read() -> str:
        started.set()
        await finish.wait()
        return "ok"

    @app.get("/health")
    @app.post("/v1/actions/decision")
    @app.post("/internal/alerts/pubsub")
    async def other() -> str:
        return "ok"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        first = asyncio.create_task(c.get("/v1/incidents"))
        try:
            async with asyncio.timeout(3):
                await started.wait()
                busy = await c.get("/v1/incidents")
                assert busy.status_code == 503 and busy.headers["retry-after"] == "2"
                assert (await c.get("/health")).status_code == 200
                assert (await c.post("/v1/actions/decision")).status_code == 200
                assert (await c.post("/internal/alerts/pubsub")).status_code == 200
        finally:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        finish.set()
        assert (await c.get("/v1/incidents")).status_code == 200


async def test_read_limit_queues_brief_burst_before_rejecting() -> None:
    import asyncio

    from fastapi import FastAPI

    from rr_api.main import DashboardReadLimit

    app = FastAPI()
    first_started = asyncio.Event()
    finish = asyncio.Event()

    @app.get("/v1/me")
    async def me() -> str:
        first_started.set()
        await finish.wait()
        return "ok"

    limited = DashboardReadLimit(app, limit=1, wait_s=1)
    transport = httpx.ASGITransport(app=limited)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        async with asyncio.timeout(3):
            first = asyncio.create_task(c.get("/v1/me"))
            await first_started.wait()
            second = asyncio.create_task(c.get("/v1/me"))
            await asyncio.sleep(0)
            assert not second.done()
            finish.set()
            assert (await first).status_code == (await second).status_code == 200


async def test_dashboard_read_limit_is_opt_in_and_local(deps: WorkerDeps) -> None:
    from rr_api.main import DashboardReadLimit

    def enabled(**overrides: Any) -> bool:
        app = create_app(deps.settings.model_copy(update=overrides))
        return any(m.cls is DashboardReadLimit for m in app.user_middleware)

    assert not enabled()
    assert enabled(app_env="local", sim_read_limits=True)
    assert not enabled(app_env="production", sim_read_limits=True)


async def test_dashboard_reads_use_one_checkout_and_honor_revocation(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock, engine: AsyncEngine
) -> None:
    from sqlalchemy import delete, event

    inc = await investigate(deps, clock, "revision_regression_01", "a")
    h = auth(deps, clock, "view-1")
    paths = [
        "/v1/incidents?limit=50",
        f"/v1/incidents/{inc.id}",
        f"/v1/incidents/{inc.id}/timeline",
    ]
    checkouts = 0

    @event.listens_for(engine.sync_engine, "checkout")
    def count(*args: Any) -> None:
        nonlocal checkouts
        checkouts += 1

    for path in paths:
        checkouts = 0
        assert (await api.get(path, headers=h)).status_code == 200
        assert checkouts == 1, path

    async with transaction(deps.sessions) as s:
        await s.execute(delete(Operator).where(Operator.subject == "view-1"))
    for path in paths:
        assert (await api.get(path, headers=h)).status_code == 403


async def test_dashboard_data_is_fresh_after_decision(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock
) -> None:
    inc = await investigate(deps, clock, "revision_regression_01", "a")
    a = await proposal(deps, inc)
    h = auth(deps, clock, "view-1")
    url = f"/v1/incidents/{inc.id}"
    before = (await api.get(url, headers=h)).json()
    assert before["action"]["decision"] is None
    assert before["incident"]["active"]
    r = await api.post(
        f"/v1/actions/{a.id}/decision", json=body(a, "reject"), headers=auth(deps, clock)
    )
    assert r.status_code == 200
    after = (await api.get(url, headers=h)).json()
    assert after["action"]["decision"]["decision"] == "reject"
    assert not after["incident"]["active"]
    page = await api.get("/v1/incidents?service=checkout&state=ESCALATED", headers=h)
    assert page.json()["items"] == [after["incident"]]


async def test_timeline_empty_and_unknown_incident(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock
) -> None:
    import uuid

    from rr_db.models import Service

    h = auth(deps, clock, "view-1")
    incident_id = uuid.uuid4()
    url = f"/v1/incidents/{incident_id}/timeline"
    assert (await api.get(url, headers=h)).status_code == 404
    async with transaction(deps.sessions) as s:
        service_id = (await s.execute(select(Service.id))).scalar_one()
        s.add(
            Incident(
                id=incident_id,
                service_id=service_id,
                provider_incident_key="no-audit-yet",
                opened_at=clock.now(),
            )
        )
    assert (await api.get(url, headers=h)).json() == []


@pytest.mark.parametrize(("pool", "slots"), [(5, 5), (1, 1), (0, 40), (50, 40)])
async def test_lab_read_limit_respects_reusable_pool(
    deps: WorkerDeps, pool: int, slots: int
) -> None:
    from rr_api.main import DashboardReadLimit

    settings = deps.settings.model_copy(update={"db_pool_size": pool, "sim_read_limits": True})
    app = create_app(settings)
    middleware = next(m for m in app.user_middleware if m.cls is DashboardReadLimit)
    assert middleware.kwargs["limit"] == slots


async def test_snapshot_cache_rechecks_role_and_invalidates_across_replicas(
    deps: WorkerDeps, clock: FakeClock, api: httpx.AsyncClient
) -> None:
    from sqlalchemy import delete, event, text

    settings = deps.settings.model_copy(update={"dashboard_snapshot_cache": True})
    app = create_app(settings, clock=clock)
    inc = await investigate(deps, clock, "revision_regression_01", "a")
    a = await proposal(deps, inc)
    h = auth(deps, clock, "view-1")
    url = f"/v1/incidents/{inc.id}"
    paths = ["/v1/incidents", url, url + "/timeline"]
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    async def served_from_cache(path: str, expected: bytes) -> None:
        # A hit costs one statement: the role check that also reads the snapshot. Any
        # transaction elsewhere in the cluster (autovacuum's ANALYZE writes pg_statistic)
        # moves the snapshot and turns a hit into a correct miss, so retry such a miss.
        for _ in range(3):
            statements.clear()
            assert (await cached.get(path, headers=h)).content == expected
            if len(statements) == 1:
                assert "operators" in statements[0]
                return
        pytest.fail(f"{path} was never served from the cache: {statements}")

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as cached,
    ):
        for engine in (app.state.engine, app.state.read_cache.lookup):
            event.listen(engine.sync_engine, "before_cursor_execute", record)
        for path in paths:
            first = await cached.get(path, headers=h)
            assert first.status_code == 200
            assert first.content == (await api.get(path, headers=h)).content
            await served_from_cache(path, first.content)

        # A newer snapshot is never answered from an older one, even with no write here.
        detail = (await cached.get(url, headers=h)).content
        async with transaction(deps.sessions) as s:
            await s.execute(text("ANALYZE operators"))
        statements.clear()
        assert (await cached.get(url, headers=h)).content == detail
        assert len(statements) > 1
        await served_from_cache(url, detail)

        # A write through another app must invalidate the whole representation.
        assert (await cached.get(paths[0] + "?state=ESCALATED", headers=h)).json()["items"] == []
        response = await api.post(
            f"/v1/actions/{a.id}/decision", json=body(a, "reject"), headers=auth(deps, clock)
        )
        assert response.status_code == 200
        for path in paths:
            assert (await cached.get(path, headers=h)).content == (
                await api.get(path, headers=h)
            ).content

        async with transaction(deps.sessions) as s:
            await s.execute(delete(Operator).where(Operator.subject == "view-1"))
        for path in paths:
            assert (await cached.get(path, headers=h)).status_code == 403


def test_snapshot_cache_is_bounded_and_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    from rr_api import read_cache

    monkeypatch.setattr(read_cache, "monotonic", lambda: 0.0)
    cache = read_cache.ReadCache()
    for i in range(257):
        cache.put((i,), b"body")
    assert cache.get((0,)) is None and cache.get((1,)) == b"body"
    cache.put(("large",), b"x" * 65537)
    assert cache.get(("large",)) is None
    monkeypatch.setattr(read_cache, "monotonic", lambda: 6.0)
    assert cache.get((1,)) is None
