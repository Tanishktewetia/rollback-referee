"""Synthetic pending approvals for the local, model-free operator race only.

This fixture starts at the approval boundary. It does not assess investigation or
policy. Real decisions, executor jobs and simulated traffic writes follow the seed.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from rr_db import jobs
from rr_db.engine import make_engine, make_sessionmaker, transaction
from rr_db.models import Action, Incident, Investigation
from rr_db.repositories import audit, upsert_service
from rr_domain.proposal import build_proposal
from rr_domain.schemas import TrafficTarget
from rr_sim.director.clients import CloudClient
from rr_sim.load import docker

LAB_PROJECT = "rr-sim"
LAB_DB = "postgresql+asyncpg://referee:referee@localhost:5544/referee"
LAB_CLOUD = "http://localhost:9100"
LAB_EDGE = "http://localhost:8100"


async def seed_proposals(count: int, run_id: str) -> list[str]:
    """Create new simulator services only, with no live-model or production endpoint."""
    for i in range(1, 4):
        if docker("exec", f"{LAB_PROJECT}-executor-{i}", "printenv", "RUN_ADMIN") != "sim":
            raise RuntimeError("race seeding requires three simulated executors")
        if docker("exec", f"{LAB_PROJECT}-worker-{i}", "printenv", "MODEL") != "replay":
            raise RuntimeError("race seeding requires three replay workers")

    cloud = CloudClient(LAB_CLOUD)
    engine = make_engine(LAB_DB, pool_size=1)
    ids: list[str] = []
    try:
        for i in range(count):
            project = f"sim-race-{run_id}-{i:02d}"
            base = await cloud.create_service(project, rps=0)
            target = base["service"]["traffic"][0]["revision"]
            await cloud.deploy(project, percent=30, message="operator race fixture")
            snapshot = (await cloud.state(project))["service"]
            now = datetime.now(UTC)
            async with transaction(make_sessionmaker(engine)) as s:
                svc = await upsert_service(
                    s,
                    project=project,
                    region="us-central1",
                    env="staging",
                    name="checkout",
                    owner="payments-team",
                    rollback_enabled=True,
                    probe_id="checkout-synthetic",
                )
                inc = Incident(
                    id=uuid.uuid4(),
                    service_id=svc.id,
                    provider_incident_key=project,
                    state="AWAITING_APPROVAL",
                    opened_at=now,
                    summary="Synthetic operator race (no investigation or policy evaluation)",
                )
                s.add(inc)
                await s.flush()
                inv = Investigation(
                    id=uuid.uuid4(),
                    incident_id=inc.id,
                    attempt=1,
                    status="completed",
                    model_id="sim-race-fixture",
                    started_at=now,
                    finished_at=now,
                )
                s.add(inv)
                await s.flush()
                proposal = build_proposal(
                    service=f"projects/{project}/locations/us-central1/services/checkout",
                    investigation_id=str(inv.id),
                    target_revision=target,
                    etag=snapshot["etag"],
                    current_traffic=[TrafficTarget.model_validate(t) for t in snapshot["traffic"]],
                    evidence_ids=[],
                    policy_version=svc.policy_version,
                    expires_at=now + timedelta(minutes=10),
                )
                action = Action(
                    id=uuid.uuid4(),
                    incident_id=inc.id,
                    investigation_id=inv.id,
                    service_id=svc.id,
                    target_revision=target,
                    before_traffic=proposal.before_traffic,
                    after_traffic=proposal.after_traffic,
                    service_etag=proposal.etag,
                    evidence_ids=[],
                    policy_version=proposal.policy_version,
                    proposal_hash=proposal.hash(),
                    expires_at=proposal.expires_at,
                )
                s.add(action)
                await jobs.enqueue(
                    s,
                    type="expire_action",
                    aggregate_id=inc.id,
                    dedup_key=f"expire:{action.id}",
                    payload={"action_id": str(action.id)},
                    run_at=proposal.expires_at,
                    now=now,
                )
                await audit(
                    s,
                    incident_id=inc.id,
                    actor="rr-sim",
                    event_type="race_fixture_seeded",
                    details={"action_id": str(action.id)},
                    now=now,
                )
                ids.append(str(inc.id))
    finally:
        await cloud.http.aclose()
        await engine.dispose()
    return ids
