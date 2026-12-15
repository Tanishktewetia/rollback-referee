"""Shared flow helpers: a worker wired to the test database, and fixture alerts."""

from __future__ import annotations

import copy
import json
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_api.intake import process_push
from rr_db.engine import transaction
from rr_db.models import Action, Incident
from rr_db.repositories import upsert_service
from rr_domain.ports import FakeClock
from rr_domain.schemas import PubSubPush
from rr_worker.investigation import WorkerDeps
from rr_worker.main import build_deps
from tests.factories import PROJECT, REGION, push, settings_for


async def make_deps(
    database_url: str, sessions: async_sessionmaker[AsyncSession], clock: FakeClock
) -> WorkerDeps:
    async with transaction(sessions) as s:
        await upsert_service(
            s,
            project=PROJECT,
            region=REGION,
            env="staging",
            name="checkout",
            rollback_enabled=True,
        )
    d = build_deps(settings_for(database_url), clock=clock)
    d.sessions = sessions
    return d


async def post_fixture_alert(
    deps: WorkerDeps, name: str, message_id: str = "m-1", state: str = "open"
) -> None:
    """Send the bundle's alert as if Pub/Sub pushed it at the fake clock's time."""
    body = copy.deepcopy(json.loads(Path(f"fixtures/{name}/alert.json").read_text()))
    clock = deps.clock
    assert isinstance(clock, FakeClock)
    body["incident"]["started_at"] = int(clock.now().timestamp())
    body["incident"]["state"] = state
    if state == "closed":
        body["incident"]["ended_at"] = int((clock.now() + timedelta(minutes=1)).timestamp())
    async with transaction(deps.sessions) as s:
        await process_push(s, PubSubPush.model_validate(push(body, message_id)), clock.now())


async def investigate(deps: WorkerDeps, fixture: str, key: str = "m-1") -> Incident:
    """Post the fixture's alert, wait 5 minutes, and run every due worker job."""
    from rr_db.runner import run_one
    from rr_worker.main import HANDLERS

    clock = deps.clock
    assert isinstance(clock, FakeClock)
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


async def approve(deps: WorkerDeps, action: Action, decision: str = "approve") -> None:
    """Call the decision route's handler directly, as operator op-1."""
    from rr_api.auth import Principal
    from rr_api.routes.actions import DecisionIn, decide

    await decide(
        action.id,
        DecisionIn(
            decision=decision,  # type: ignore[arg-type]
            proposal_hash=action.proposal_hash,
            expected_version=action.version,
        ),
        Principal(subject="op-1", email="op-1@example.com", role="operator"),
        deps.sessions,
        deps.clock,
    )


async def drive(deps: WorkerDeps, executor: object, minutes: int) -> None:
    """Advance the fake clock a minute at a time, running every due job each minute."""
    from rr_db.runner import run_one
    from rr_executor.main import HANDLERS as EXECUTOR_HANDLERS
    from rr_worker.main import HANDLERS as WORKER_HANDLERS

    clock = deps.clock
    assert isinstance(clock, FakeClock)
    for _ in range(minutes):
        while await run_one(deps, WORKER_HANDLERS) or await run_one(
            executor,
            EXECUTOR_HANDLERS,  # type: ignore[arg-type]
        ):
            pass
        clock.advance(minutes=1)
