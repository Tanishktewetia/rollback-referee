"""The whole system in one process on a fake clock: intake, worker, executor, sweep.

The same handlers the services run, against a real Postgres, with time advanced a
minute at a time. Used by the eval runner and by the integration tests.
"""

from __future__ import annotations

import base64
import copy
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_api.auth import Principal
from rr_api.intake import IntakeResult, process_push
from rr_api.routes.actions import DecisionIn, decide
from rr_api.sweep import sweep
from rr_common.settings import Settings
from rr_db.engine import transaction
from rr_db.models import Action, Incident
from rr_db.repositories import upsert_service
from rr_db.runner import run_one
from rr_domain.policy import policy_for
from rr_domain.ports import FakeClock
from rr_domain.schemas import PubSubPush
from rr_domain.states import ActionState
from rr_executor.executor import ExecutorDeps
from rr_executor.main import HANDLERS as EXECUTOR_HANDLERS
from rr_executor.run_admin import RunAdminFactory
from rr_worker.investigation import WorkerDeps
from rr_worker.main import HANDLERS as WORKER_HANDLERS
from rr_worker.main import build_deps

TABLES = [
    "audit_events",
    "decisions",
    "verification_runs",
    "actions",
    "evidence",
    "investigations",
    "alert_events",
    "incidents",
    "jobs",
    "operators",
    "services",
]
OPERATOR = Principal(subject="eval-operator", email="eval-operator@example.com", role="operator")


def pubsub_push(body: dict[str, Any] | str, message_id: str) -> dict[str, Any]:
    raw = body if isinstance(body, str) else json.dumps(body)
    return {
        "message": {"data": base64.b64encode(raw.encode()).decode(), "messageId": message_id},
        "subscription": "projects/p/subscriptions/alerts",
    }


@dataclass
class World:
    settings: Settings
    sessions: async_sessionmaker[AsyncSession]
    clock: FakeClock
    worker: WorkerDeps
    executor: ExecutorDeps

    @classmethod
    def build(
        cls, settings: Settings, sessions: async_sessionmaker[AsyncSession], clock: FakeClock
    ) -> World:
        worker = build_deps(settings, clock=clock)
        worker.sessions = sessions
        executor = ExecutorDeps(
            settings=settings,
            sessions=sessions,
            clock=clock,
            run_admin=RunAdminFactory(settings, clock),
        )
        return cls(settings, sessions, clock, worker, executor)

    async def reset(self, project: str, region: str) -> None:
        """Empty every table and register checkout, so fixtures can't see each other."""
        async with transaction(self.sessions) as s:
            await s.execute(text(f"TRUNCATE {', '.join(TABLES)} CASCADE"))
            await upsert_service(
                s,
                project=project,
                region=region,
                env="staging",
                name="checkout",
                rollback_enabled=True,
            )

    async def deliver(
        self,
        fixture: str,
        *,
        message_id: str,
        state: str = "open",
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
        fixtures_dir: str = "fixtures",
    ) -> IntakeResult:
        """Push the bundle's alert notification through intake, as Pub/Sub would."""
        path = Path(fixtures_dir) / fixture / "alert.json"
        body = copy.deepcopy(json.loads(path.read_text()))
        now = self.clock.now()
        body["incident"]["started_at"] = int((started_at or now).timestamp())
        body["incident"]["state"] = state
        if state == "closed":
            body["incident"]["ended_at"] = int((ended_at or now).timestamp())
        async with transaction(self.sessions) as s:
            return await process_push(
                s, PubSubPush.model_validate(pubsub_push(body, message_id)), now
            )

    async def run_due(self) -> int:
        """Run every job that is due now, worker and executor, until none is left."""
        ran = 0
        while await run_one(self.worker, WORKER_HANDLERS) or await run_one(
            self.executor, EXECUTOR_HANDLERS
        ):
            ran += 1
        return ran

    async def sweep(self) -> None:
        await sweep(self.sessions, self.clock.now())

    async def decide(self, action: Action, decision: str = "approve") -> None:
        await decide(
            action.id,
            DecisionIn(
                decision=decision,
                proposal_hash=action.proposal_hash,
                expected_version=action.version,
            ),
            OPERATOR,
            self.sessions,
            self.clock,
        )

    async def approve_due(self, after: timedelta) -> int:
        """Approve every proposal that has been waiting at least ``after``.

        A proposal's age comes from ``expires_at`` minus the policy's TTL, because
        ``created_at`` is the database's wall clock, not the simulated one.
        """
        async with self.sessions() as s:
            pending = (
                (await s.execute(select(Action).where(Action.state == ActionState.PROPOSED.value)))
                .scalars()
                .all()
            )
        now = self.clock.now()
        due = [
            a
            for a in pending
            if a.expires_at - policy_for(a.policy_version).proposal_ttl + after <= now
        ]
        for action in due:
            await self.decide(action)
        return len(due)

    async def incidents(self) -> list[Incident]:
        async with self.sessions() as s:
            return list((await s.execute(select(Incident))).scalars().all())

    async def step(self, minutes: int = 1) -> None:
        """Run what's due, then advance the clock."""
        for _ in range(minutes):
            await self.run_due()
            self.clock.advance(minutes=1)
