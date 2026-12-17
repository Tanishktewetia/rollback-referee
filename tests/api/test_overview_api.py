"""GET /v1/overview and /v1/services: fleet counts the dashboard's front pages read."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from rr_api.auth import mint_dev_token
from rr_api.main import create_app
from rr_db.engine import transaction
from rr_db.models import Operator
from rr_domain.ports import FakeClock
from rr_executor.executor import ExecutorDeps
from rr_worker.investigation import WorkerDeps
from tests.flows import approve, drive, investigate, proposal

pytestmark = pytest.mark.integration


@pytest.fixture
async def api(deps: WorkerDeps, clock: FakeClock) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(deps.settings, clock=clock)
    app.state.sessions = deps.sessions
    async with transaction(deps.sessions) as s:
        s.add(Operator(id=uuid.uuid4(), subject="view-1", email="v@example.com", role="viewer"))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def auth(deps: WorkerDeps, sub: str = "view-1") -> dict[str, str]:
    now = datetime.now(UTC)
    tok = mint_dev_token(deps.settings, sub, f"{sub}@example.com", now, timedelta(hours=1))
    return {"Authorization": f"Bearer {tok}"}


@pytest.mark.parametrize("path", ["/v1/overview", "/v1/services"])
async def test_needs_a_registered_viewer(
    api: httpx.AsyncClient, deps: WorkerDeps, path: str
) -> None:
    assert (await api.get(path)).status_code == 401
    assert (await api.get(path, headers=auth(deps, "nobody"))).status_code == 403
    assert (await api.get(path, headers=auth(deps))).status_code == 200


async def test_empty_fleet_has_fourteen_zero_days(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock
) -> None:
    o = (await api.get("/v1/overview", headers=auth(deps))).json()
    assert o["window_days"] == 14 and len(o["daily"]) == 14
    assert o["daily"][-1]["day"] == clock.now().date().isoformat()
    assert o["window_start"].startswith((clock.now().date() - timedelta(days=13)).isoformat())
    assert all(d["resolved"] == d["escalated"] == d["active"] == 0 for d in o["daily"])
    assert (o["active"], o["opened"], o["pending_approvals"]) == (0, 0, [])
    assert o["median_minutes_to_resolve"] is None


async def test_counts_follow_incidents_through_approval_and_resolve(
    api: httpx.AsyncClient, deps: WorkerDeps, executor: ExecutorDeps, clock: FakeClock
) -> None:
    h = auth(deps)
    regression = await investigate(deps, "revision_regression_01", "a")
    await investigate(deps, "shared_dependency_01", "b")
    action = await proposal(deps, regression)

    o = (await api.get("/v1/overview", headers=h)).json()
    assert (o["active"], o["awaiting_approval"], o["opened"], o["escalated"]) == (1, 1, 2, 1)
    [pending] = o["pending_approvals"]
    assert pending["action_id"] == str(action.id)
    assert pending["incident_id"] == str(regression.id)
    assert pending["target_revision"] == action.target_revision
    today = o["daily"][-1]
    assert (today["resolved"], today["escalated"], today["active"]) == (0, 1, 1)

    svc = {s["name"]: s for s in (await api.get("/v1/services", headers=h)).json()}
    assert svc["checkout"]["active_incidents"] == 1
    assert svc["checkout"]["incidents_in_window"] == 2
    assert svc["checkout"]["rollbacks_in_window"] == 0

    await approve(deps, action)
    await drive(deps, executor, 20)

    o = (await api.get("/v1/overview", headers=h)).json()
    assert (o["active"], o["awaiting_approval"], o["resolved"]) == (0, 0, 1)
    assert o["rollbacks_applied"] == 1 and o["pending_approvals"] == []
    assert o["median_minutes_to_resolve"] is not None and o["median_minutes_to_resolve"] > 0
    assert sum(d["resolved"] for d in o["daily"]) == 1
    svc = {s["name"]: s for s in (await api.get("/v1/services", headers=h)).json()}
    assert svc["checkout"]["active_incidents"] == 0
    assert svc["checkout"]["rollbacks_in_window"] == 1


async def test_an_expired_proposal_is_not_waiting_for_anyone(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock
) -> None:
    inc = await investigate(deps, "revision_regression_01", "a")
    action = await proposal(deps, inc)
    clock.advance(seconds=(action.expires_at - clock.now()).total_seconds() + 1)
    o = (await api.get("/v1/overview", headers=auth(deps))).json()
    assert o["pending_approvals"] == []


async def test_old_incidents_fall_out_of_the_window(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock
) -> None:
    await investigate(deps, "shared_dependency_01", "a")
    clock.advance(minutes=15 * 24 * 60)
    o = (await api.get("/v1/overview", headers=auth(deps))).json()
    assert o["opened"] == 0 and o["escalated"] == 0
    svc = {s["name"]: s for s in (await api.get("/v1/services", headers=auth(deps))).json()}
    assert svc["checkout"]["incidents_in_window"] == 0
    assert svc["checkout"]["last_incident_at"] is not None
