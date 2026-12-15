"""Shared flow helpers: a worker wired to the test database, and fixture alerts."""

from __future__ import annotations

import copy
import json
from datetime import timedelta
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_api.intake import process_push
from rr_db.engine import transaction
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
