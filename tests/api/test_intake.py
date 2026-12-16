from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_api.main import create_app
from rr_db.engine import transaction
from rr_db.models import AlertEvent, AuditEvent, Incident, Job
from rr_db.repositories import transition_incident, upsert_service
from rr_domain.ports import FakeClock
from rr_domain.states import IncidentState
from rr_worker.investigation import WorkerDeps
from tests.factories import PROJECT, REGION, alert_body, push, settings_for

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture
async def client(
    database_url: str, sessions: Sessions, clock: FakeClock
) -> AsyncIterator[httpx.AsyncClient]:
    async with transaction(sessions) as s:
        await upsert_service(
            s,
            project=PROJECT,
            region=REGION,
            env="staging",
            name="checkout",
            rollback_enabled=True,
        )
    app = create_app(settings_for(database_url), clock=clock)
    app.state.sessions = sessions
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _count(sessions: Sessions, model: type) -> int:
    async with sessions() as s:
        return int((await s.execute(select(func.count()).select_from(model))).scalar_one())


async def test_three_duplicate_alerts_become_one_incident_and_one_job(
    client: httpx.AsyncClient, sessions: Sessions
) -> None:
    """Phase 1 gate: redelivery and duplicate notifications collapse."""
    body = alert_body()
    r1 = await client.post("/internal/alerts/pubsub", json=push(body, "m-1"))
    r2 = await client.post("/internal/alerts/pubsub", json=push(body, "m-1"))  # redelivery
    r3 = await client.post("/internal/alerts/pubsub", json=push(body, "m-2"))  # re-notify
    assert [r.status_code for r in (r1, r2, r3)] == [204, 204, 204]
    assert await _count(sessions, Incident) == 1
    assert await _count(sessions, Job) == 1
    assert await _count(sessions, AlertEvent) == 2
    async with sessions() as s:
        incident = (await s.execute(select(Incident))).scalar_one()
        job = (await s.execute(select(Job))).scalar_one()
        types = (await s.execute(select(AuditEvent.event_type))).scalars().all()
    assert incident.state == "OPEN"
    assert incident.severity == "critical"
    assert job.type == "investigate"
    assert job.aggregate_id == incident.id
    assert sorted(types) == ["alert_duplicate_open", "incident_opened"]


async def test_unknown_service_is_recorded_but_opens_nothing(
    client: httpx.AsyncClient, sessions: Sessions
) -> None:
    r = await client.post(
        "/internal/alerts/pubsub", json=push(alert_body(service="billing"), "m-9")
    )
    assert r.status_code == 204
    assert await _count(sessions, Incident) == 0
    assert await _count(sessions, AlertEvent) == 1


async def test_unparseable_message_is_acknowledged_not_looped(
    client: httpx.AsyncClient, sessions: Sessions
) -> None:
    r1 = await client.post("/internal/alerts/pubsub", json=push("not json at all", "m-x"))
    r2 = await client.post("/internal/alerts/pubsub", json=push({"version": "1.2"}, "m-y"))
    assert (r1.status_code, r2.status_code) == (204, 204)
    async with sessions() as s:
        types = (await s.execute(select(AuditEvent.event_type))).scalars().all()
    assert types == ["alert_unparseable", "alert_unparseable"]


@pytest.mark.parametrize("field", ["started_at", "ended_at"])
@pytest.mark.parametrize("ts", [1764590400000, 253402300800, -(10**12), 0])
async def test_out_of_range_timestamp_is_acknowledged_not_looped(
    client: httpx.AsyncClient, sessions: Sessions, field: str, ts: int
) -> None:
    """Milliseconds instead of seconds, year 10000 or a negative epoch used to crash intake
    with a 500, which Pub/Sub redelivers until the message is dead-lettered."""
    body = alert_body(state="closed" if field == "ended_at" else "open")
    body["incident"][field] = ts
    r = await client.post("/internal/alerts/pubsub", json=push(body, f"m-{field}-{ts}"))
    assert r.status_code == 204
    assert await _count(sessions, Incident) == 0
    async with sessions() as s:
        types = (await s.execute(select(AuditEvent.event_type))).scalars().all()
    assert types == ["alert_unparseable"]


async def test_console_test_message_is_only_logged(
    client: httpx.AsyncClient, sessions: Sessions
) -> None:
    r = await client.post(
        "/internal/alerts/pubsub", json=push({"version": "test", "incident": {}}, "m-t")
    )
    assert r.status_code == 204
    assert await _count(sessions, Incident) == 0


@pytest.mark.parametrize("close_first", [False, True])
async def test_close_stamped_before_the_open_never_predates_it(
    client: httpx.AsyncClient, sessions: Sessions, clock: FakeClock, close_first: bool
) -> None:
    """A skewed ended_at would start verification before the incident existed, so the
    recovery deadline would already be past and the first check would be final."""
    started = clock.now() - timedelta(minutes=5)
    skewed_end = started - timedelta(hours=1)
    opened = push(alert_body(started=started), "m-open")
    closed = push(alert_body(state="closed", started=started, ended=skewed_end), "m-close")
    for message in (closed, opened) if close_first else (opened, closed):
        assert (await client.post("/internal/alerts/pubsub", json=message)).status_code == 204
    async with sessions() as s:
        incident = (await s.execute(select(Incident))).scalar_one()
    assert incident.closed_signal_at == incident.opened_at == started


async def test_open_stamped_in_the_future_is_investigated_now(
    client: httpx.AsyncClient, sessions: Sessions, clock: FakeClock
) -> None:
    """The investigation waits for opened_at + ingestion lag; a started_at days ahead
    (clock skew, a bad payload) would have postponed it by days."""
    body = alert_body(started=clock.now() + timedelta(days=2))
    assert (await client.post("/internal/alerts/pubsub", json=push(body, "m-f"))).status_code == 204
    async with sessions() as s:
        incident = (await s.execute(select(Incident))).scalar_one()
    assert incident.opened_at == clock.now()


async def test_close_before_open(
    client: httpx.AsyncClient, sessions: Sessions, clock: FakeClock
) -> None:
    started = clock.now() - timedelta(minutes=10)
    ended = clock.now() - timedelta(minutes=2)
    close = alert_body(state="closed", started=started, ended=ended)
    await client.post("/internal/alerts/pubsub", json=push(close, "m-close"))
    assert await _count(sessions, Incident) == 0

    await client.post("/internal/alerts/pubsub", json=push(alert_body(started=started), "m-open"))
    async with sessions() as s:
        incident = (await s.execute(select(Incident))).scalar_one()
        linked = (
            (await s.execute(select(AlertEvent).where(AlertEvent.incident_id == incident.id)))
            .scalars()
            .all()
        )
    assert incident.closed_signal_at == ended
    assert incident.state == "OPEN"  # still investigated; it routes to verification
    assert len(linked) == 2
    assert await _count(sessions, Job) == 1


async def test_close_on_escalated_incident_starts_verification(
    client: httpx.AsyncClient, sessions: Sessions, clock: FakeClock
) -> None:
    await client.post("/internal/alerts/pubsub", json=push(alert_body(), "m-1"))
    async with transaction(sessions) as s:
        inc = (await s.execute(select(Incident))).scalar_one()
        await transition_incident(
            s,
            inc.id,
            expected=IncidentState.OPEN,
            new=IncidentState.INVESTIGATING,
            now=clock.now(),
        )
        await transition_incident(
            s,
            inc.id,
            expected=IncidentState.INVESTIGATING,
            new=IncidentState.ESCALATED,
            now=clock.now(),
        )
    await client.post(
        "/internal/alerts/pubsub",
        json=push(alert_body(state="closed", ended=clock.now()), "m-2"),
    )
    async with sessions() as s:
        inc = (await s.execute(select(Incident))).scalar_one()
        job_types = sorted((await s.execute(select(Job.type))).scalars().all())
    assert inc.state == "VERIFYING"
    assert job_types == ["investigate", "verify"]


async def test_new_alert_after_resolved_opens_new_incident(
    client: httpx.AsyncClient, sessions: Sessions, clock: FakeClock
) -> None:
    await client.post("/internal/alerts/pubsub", json=push(alert_body(), "m-1"))
    async with transaction(sessions) as s:
        inc = (await s.execute(select(Incident))).scalar_one()
        for src, dst in [
            (IncidentState.OPEN, IncidentState.VERIFYING),
            (IncidentState.VERIFYING, IncidentState.RESOLVED),
        ]:
            await transition_incident(s, inc.id, expected=src, new=dst, now=clock.now())
    await client.post("/internal/alerts/pubsub", json=push(alert_body(), "m-3"))
    assert await _count(sessions, Incident) == 2


async def test_health(client: httpx.AsyncClient) -> None:
    assert (await client.get("/health")).json() == {"status": "ok"}


async def test_intake_survives_generic_plans(deps: WorkerDeps) -> None:
    """Regression: the live-key ON CONFLICT used a bind parameter in its index predicate.

    asyncpg prepares statements, and after 5 executions Postgres switches to a generic
    plan, which can't match a parameterized predicate to the partial unique index. The
    sixth alert on a connection then failed. Found by the eval runner.
    """
    from tests.flows import post_fixture_alert

    for i in range(8):
        await post_fixture_alert(deps, "revision_regression_01", message_id=f"gp-{i}")
        async with transaction(deps.sessions) as s:
            await s.execute(
                text("UPDATE incidents SET state = 'RESOLVED' WHERE state <> 'RESOLVED'")
            )
    async with deps.sessions() as s:
        n = (await s.execute(text("SELECT count(*) FROM incidents"))).scalar_one()
    assert n == 8


@pytest.mark.parametrize(
    "bad",
    ["nul \x00 byte", "lone \ud800 surrogate"],
    ids=["nul", "surrogate"],
)
async def test_unstorable_characters_never_poison_intake(
    client: httpx.AsyncClient, sessions: Sessions, bad: str
) -> None:
    """Postgres rejects NUL in text and JSONB, and a lone surrogate can't be encoded as
    UTF-8: either used to 500 every redelivery until the alert dead-lettered."""
    body = alert_body()
    body["incident"]["summary"] = bad
    body["incident"]["resource"]["labels"]["revision_name"] = bad
    assert (await client.post("/internal/alerts/pubsub", json=push(body, "m-u"))).status_code == 204
    unknown = alert_body(key="0.inc-2", service=f"check{bad}")
    assert (
        await client.post("/internal/alerts/pubsub", json=push(unknown, "m-v"))
    ).status_code == 204
    async with sessions() as s:
        incident = (await s.execute(select(Incident))).scalar_one()
    assert "\x00" not in incident.summary and "\ud800" not in incident.summary


async def test_unknown_symptom_and_long_labels_still_open_an_incident(
    client: httpx.AsyncClient, sessions: Sessions
) -> None:
    """GCP label values run to 63 characters; the symptom and severity columns hold 32."""
    body = alert_body()
    body["incident"]["policy_user_labels"]["symptom"] = "latency_p99_regression_checkout_api"
    body["incident"]["severity"] = "S" * 40
    assert (await client.post("/internal/alerts/pubsub", json=push(body, "m-s"))).status_code == 204
    async with sessions() as s:
        incident = (await s.execute(select(Incident))).scalar_one()
        opened = (
            await s.execute(select(AuditEvent).where(AuditEvent.event_type == "incident_opened"))
        ).scalar_one()
    assert incident.symptom == "5xx_spike"
    assert len(incident.severity) <= 32
    assert opened.details["symptom_label"] == "latency_p99_regression_checkout_api"


async def test_a_late_close_is_not_adopted_by_the_next_incident(
    client: httpx.AsyncClient, sessions: Sessions, clock: FakeClock
) -> None:
    """Cloud Monitoring closes K after the referee already resolved it; hours later K
    opens again. The new incident must start a fresh lifecycle, not inherit that close."""
    started = clock.now() - timedelta(minutes=5)
    first = push(alert_body(started=started), "m-1")
    assert (await client.post("/internal/alerts/pubsub", json=first)).status_code == 204
    async with sessions() as s:
        old = (await s.execute(select(Incident))).scalar_one()
    async with transaction(sessions) as s:
        await s.execute(Incident.__table__.update().values(state=IncidentState.RESOLVED.value))
    late_close = push(alert_body(state="closed", started=started, ended=clock.now()), "m-close")
    assert (await client.post("/internal/alerts/pubsub", json=late_close)).status_code == 204
    clock.advance(hours=3)
    reopen = push(alert_body(started=clock.now()), "m-2")
    assert (await client.post("/internal/alerts/pubsub", json=reopen)).status_code == 204
    async with sessions() as s:
        new = (await s.execute(select(Incident).where(Incident.id != old.id))).scalar_one()
        close_owner = (
            await s.execute(
                select(AlertEvent.incident_id).where(AlertEvent.message_id == "m-close")
            )
        ).scalar_one()
    assert new.closed_signal_at is None
    assert close_owner == old.id
