"""Contract tests: the sim adapters against the simulated Cloud Run region, in process.

The region runs the real checkout app per revision behind its load balancer; these tests
send traffic through it and read it back through ``SimTelemetry`` / ``SimRunAdmin``,
the same classes the worker and executor use in the simulation lab.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest
import time_machine

from rr_domain.ports import EtagMismatch, RunAdminError, RunAdminTimeout, ServiceRef, TelemetryError
from rr_domain.schemas import TrafficTarget
from rr_sim.cloud import app as cloud_app
from rr_sim.cloud.app import create_app
from rr_sim.cloud.model import minute_of, now_utc
from rr_telemetry.sim import SimRunAdmin, SimTelemetry

REF = ServiceRef(project="sim-test", region="us-central1", env="staging", name="checkout")
BODY = {"items": [{"sku": "a", "qty": 1, "price_cents": 100}]}


@pytest.fixture
def app() -> object:
    return create_app(alert_push_url=None)


@pytest.fixture
async def http(app: object) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://sim") as c:
        yield c  # type: ignore[misc]


async def _create(http: httpx.AsyncClient, **kw: object) -> dict[str, object]:
    body = {"project": REF.project, "rps": 0, **kw}
    resp = await http.post("/control/services", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()  # type: ignore[no-any-return]


async def test_traffic_is_split_recorded_and_read_back(http: httpx.AsyncClient) -> None:
    await _create(http, backfill_minutes=35)
    resp = await http.post(
        f"/control/services/{REF.project}/{REF.region}/checkout/deploy",
        json={
            "commit": "9f3a2c1",
            "message": "pricing: derive shipping tier",
            "behavior": {"fault_rate": 1.0, "fault_message": "KeyError: 'shipping_tier'"},
            "percent": 50,
        },
    )
    bad = resp.json()["revision"]
    served: dict[str, int] = {}
    for _ in range(200):
        r = await http.post(f"/run/{REF.project}/checkout/checkout", json=BODY)
        rev = r.headers["x-sim-revision"]
        served[rev] = served.get(rev, 0) + 1
        assert (r.status_code == 500) == (rev == bad)
    assert len(served) == 2 and min(served.values()) > 50  # roughly 50/50

    tel = SimTelemetry("http://sim", client=http)
    now = now_utc()
    # The live minute is not visible yet (ingestion delay); the backfill is.
    series = await tel.request_series(REF, now - timedelta(minutes=40), now)
    assert {s.revision for s in series} == {next(r for r in served if r != bad)}
    with time_machine.travel(now + timedelta(minutes=2), tick=False):
        later = now_utc()
        series = await tel.request_series(REF, now - timedelta(minutes=40), later)
        groups = await tel.error_groups(REF, now - timedelta(minutes=5), later, None)
    by_rev = {s.revision: s for s in series}
    assert sum(p.errors_5xx for p in by_rev[bad].points) == served[bad]
    assert groups[0].fingerprint == "KeyError: 'shipping_tier'" and groups[0].revision == bad

    history = await tel.revision_history(REF, now - timedelta(days=2), now + timedelta(minutes=1))
    assert [r.name for r in history.revisions][-1] == bad
    assert len(history.traffic_changes) == 2
    assert all(r.labels["rollback-compatible"] == "true" for r in history.revisions)


async def test_traffic_update_is_etag_conditioned(http: httpx.AsyncClient) -> None:
    await _create(http)
    await http.post(
        f"/control/services/{REF.project}/{REF.region}/checkout/deploy", json={"percent": 30}
    )
    admin = SimRunAdmin("http://sim", client=http, poll_interval_s=0.01)
    snap = await admin.get_service(REF)
    stable = max(snap.traffic, key=lambda t: t.percent).revision
    with pytest.raises(EtagMismatch):
        await admin.update_traffic(REF, [TrafficTarget(revision=stable, percent=100)], "etag-old")
    op = await admin.update_traffic(REF, [TrafficTarget(revision=stable, percent=100)], snap.etag)
    assert not op.done
    with time_machine.travel(now_utc() + timedelta(seconds=5), tick=False):
        assert (await admin.wait_operation(op.name, 1.0)).done
    after = await admin.get_service(REF)
    assert [t.model_dump() for t in after.traffic] == [{"revision": stable, "percent": 100}]
    assert after.etag != snap.etag and after.generation == snap.generation + 1
    with pytest.raises(RunAdminError):
        await admin.update_traffic(REF, [TrafficTarget(revision="nope", percent=100)], after.etag)


async def test_injected_failures_map_to_port_exceptions(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _create(http)
    path = f"/control/services/{REF.project}/{REF.region}/checkout"
    await http.patch(path, json={"faults": {"telemetry_down": True}})
    tel = SimTelemetry("http://sim", client=http)
    with pytest.raises(TelemetryError):
        await tel.request_series(REF, now_utc() - timedelta(minutes=5), now_utc())

    monkeypatch.setattr(cloud_app, "LATE_ANSWER_S", 0.5)
    await http.patch(path, json={"faults": {"timeout_next_update": True}})
    admin = SimRunAdmin("http://sim", client=http)
    snap = await admin.get_service(REF)
    rev = snap.traffic[0].revision
    # ASGITransport has no timeouts, so give up on the late answer the way httpx would.
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            admin.update_traffic(REF, [TrafficTarget(revision=rev, percent=100)], snap.etag), 0.1
        )
    state = (await http.get(path)).json()
    assert state["updates"] == 1  # the write landed even though the caller gave up

    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("late", request=request)

    def unavailable(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "busy"})

    for handler in (raise_timeout, unavailable):
        mocked = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://sim")
        with pytest.raises(RunAdminTimeout):
            await SimRunAdmin("http://sim", client=mocked).update_traffic(REF, [], "e")
        with pytest.raises(TelemetryError):
            await SimTelemetry("http://sim", client=mocked).probe_results(
                REF, now_utc(), now_utc(), None
            )


async def test_metric_gap_and_idle_minutes_write_no_points(http: httpx.AsyncClient) -> None:
    await _create(http, backfill_minutes=10)
    now = now_utc()
    gap_from = minute_of(now) - timedelta(minutes=5)
    await http.patch(
        f"/control/services/{REF.project}/{REF.region}/checkout",
        json={
            "faults": {
                "gap_from": gap_from.isoformat(),
                "gap_to": (gap_from + timedelta(minutes=2)).isoformat(),
            }
        },
    )
    series = await SimTelemetry("http://sim", client=http).request_series(
        REF, now - timedelta(minutes=10), now
    )
    starts = {p.start for s in series for p in s.points}
    assert gap_from not in starts and gap_from + timedelta(minutes=1) not in starts
    assert gap_from + timedelta(minutes=2) in starts


@pytest.mark.parametrize("failure", [500, 502, "reset", "invalid_body"])
async def test_ambiguous_traffic_write_requires_reconciliation(failure: int | str) -> None:
    def lose_response(request: httpx.Request) -> httpx.Response:
        if failure == "reset":
            raise httpx.ReadError("connection lost", request=request)
        if failure == "invalid_body":
            return httpx.Response(200, text="incomplete")
        return httpx.Response(int(failure))

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lose_response), base_url="http://sim"
    ) as client:
        with pytest.raises(RunAdminTimeout):
            await SimRunAdmin("http://sim", client=client).update_traffic(REF, [], "e")
