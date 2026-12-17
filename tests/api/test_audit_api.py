"""GET /v1/audit, /v1/audit/types and /v1/audit.csv."""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from rr_api.auth import mint_dev_token
from rr_api.main import create_app
from rr_db.engine import transaction
from rr_db.models import AuditEvent, Operator
from rr_domain.ports import FakeClock
from rr_worker.investigation import WorkerDeps
from tests.flows import investigate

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


@pytest.mark.parametrize("path", ["/v1/audit", "/v1/audit/types", "/v1/audit.csv"])
async def test_needs_a_registered_viewer(
    api: httpx.AsyncClient, deps: WorkerDeps, path: str
) -> None:
    assert (await api.get(path)).status_code == 401
    assert (await api.get(path, headers=auth(deps, "nobody"))).status_code == 403
    assert (await api.get(path, headers=auth(deps))).status_code == 200


async def test_newest_first_paged_on_seq_and_filtered(
    api: httpx.AsyncClient, deps: WorkerDeps
) -> None:
    h = auth(deps)
    await investigate(deps, "revision_regression_01", "a")
    await investigate(deps, "shared_dependency_01", "b")

    everything = (await api.get("/v1/audit", params={"limit": 200}, headers=h)).json()
    seqs = [e["seq"] for e in everything["items"]]
    assert seqs == sorted(seqs, reverse=True) and everything["next_cursor"] is None
    assert all(e["service"] == "checkout" for e in everything["items"])

    # Walking the pages gives every event once, in the same order.
    walked, cursor = [], None
    while True:
        params: dict[str, str | int] = {"limit": 3, **({"cursor": cursor} if cursor else {})}
        page = (await api.get("/v1/audit", params=params, headers=h)).json()
        walked += [e["seq"] for e in page["items"]]
        if not (cursor := page["next_cursor"]):
            break
    assert walked == seqs

    types = (await api.get("/v1/audit/types", headers=h)).json()
    assert types == sorted(types) and "incident_opened" in types and "action_proposed" in types
    opened = await api.get("/v1/audit", params={"event_type": "incident_opened"}, headers=h)
    assert [e["event_type"] for e in opened.json()["items"]] == ["incident_opened"] * 2
    by_actor = (await api.get("/v1/audit", params={"actor": "POLICY"}, headers=h)).json()
    assert by_actor["items"] and all(e["actor"].startswith("policy") for e in by_actor["items"])
    none = await api.get("/v1/audit", params={"service": "payments"}, headers=h)
    assert none.json()["items"] == []
    assert (await api.get("/v1/audit", params={"cursor": 0}, headers=h)).status_code == 422


async def test_csv_matches_the_filters_and_cannot_run_formulas(
    api: httpx.AsyncClient, deps: WorkerDeps, clock: FakeClock
) -> None:
    h = auth(deps)
    await investigate(deps, "revision_regression_01", "a")
    async with transaction(deps.sessions) as s:
        s.add(
            AuditEvent(
                id=uuid.uuid4(),
                actor='=HYPERLINK("http://evil.example","x")',
                event_type="note",
                details={"reason": "-1+1"},
                at=clock.now(),
            )
        )

    r = await api.get("/v1/audit.csv", headers=h)
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert rows[0]["event_type"] == "note"  # newest first
    assert rows[0]["actor"].startswith("'=")
    assert rows[0]["service"] == "" and rows[0]["details"] == '{"reason":"-1+1"}'
    assert {row["service"] for row in rows[1:]} == {"checkout"}

    proposed = await api.get("/v1/audit.csv", params={"event_type": "action_proposed"}, headers=h)
    assert [row["event_type"] for row in csv.DictReader(io.StringIO(proposed.text))] == [
        "action_proposed"
    ]
