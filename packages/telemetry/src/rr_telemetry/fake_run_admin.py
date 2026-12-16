"""In-memory Cloud Run Admin for local runs and the eval.

It behaves the way the executor relies on the real API behaving:

- ``update_traffic`` is conditioned on the etag: a stale etag raises ``EtagMismatch``
  and changes nothing. A successful write bumps the etag and the generation.
- A bundle can schedule someone else's deploy (``concurrent_deploy``), which lands when
  the clock passes its time, before the next call is answered.
- A bundle can make the next update time out after it was applied
  (``run_admin_timeout``), so the executor has to reconcile instead of retrying blindly.

State can be saved to a JSON file so it survives a restart of the executor container.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from rr_domain.ports import (
    Clock,
    EtagMismatch,
    Operation,
    RunAdminError,
    RunAdminTimeout,
    ServiceRef,
)
from rr_domain.schemas import RevisionInfo, ServiceSnapshot, TrafficTarget
from rr_telemetry.fixtures import Bundle


@dataclass
class ScheduledDeploy:
    at: datetime
    revision: RevisionInfo
    traffic: list[TrafficTarget]


@dataclass
class FakeService:
    snapshot: ServiceSnapshot
    scheduled: list[ScheduledDeploy] = field(default_factory=list)
    timeout_next_update: bool = False
    updates: int = 0


def snapshot_from_bundle(bundle: Bundle, t0: datetime, now: datetime) -> ServiceSnapshot:
    spec = bundle.spec

    def at(minute: float) -> datetime:
        return t0 + timedelta(minutes=minute)

    revisions = [
        RevisionInfo(
            name=r.name,
            created_at=at(r.created_min),
            image=r.image,
            env_fingerprint=r.env_fingerprint,
            labels=r.labels,
        )
        for r in spec.revisions
        if at(r.created_min) <= now
    ]
    changes = [c for c in spec.traffic_changes if at(c.at_min) <= now]
    traffic = (
        [TrafficTarget(revision=k, percent=v) for k, v in changes[-1].traffic.items() if v > 0]
        if changes
        else []
    )
    return ServiceSnapshot(
        name=spec.service,
        etag=spec.etag,
        generation=len(changes),
        traffic=traffic,
        revisions=revisions,
    )


class FakeRunAdmin:
    def __init__(self, clock: Clock, state_file: str | Path | None = None):
        self.clock = clock
        self.services: dict[str, FakeService] = {}
        self.operations: dict[str, Operation] = {}
        self.calls: list[str] = []
        self._state_file = Path(state_file) if state_file else None
        self._load()

    # -- setup ------------------------------------------------------------

    @staticmethod
    def key(service: ServiceRef) -> str:
        return f"{service.project}/{service.region}/{service.name}"

    def has(self, service: ServiceRef) -> bool:
        return self.key(service) in self.services

    def seed(self, service: ServiceRef, snapshot: ServiceSnapshot) -> None:
        self.services[self.key(service)] = FakeService(snapshot=snapshot)
        self._save()

    def seed_from_bundle(self, service: ServiceRef, bundle: Bundle, t0: datetime) -> None:
        self.seed(service, snapshot_from_bundle(bundle, t0, self.clock.now()))
        svc = self.services[self.key(service)]
        cd = bundle.spec.concurrent_deploy
        if cd is not None:
            svc.scheduled.append(
                ScheduledDeploy(
                    at=t0 + timedelta(minutes=cd.at_min),
                    revision=RevisionInfo(
                        name=cd.revision.name,
                        created_at=t0 + timedelta(minutes=cd.at_min),
                        image=cd.revision.image,
                        env_fingerprint=cd.revision.env_fingerprint,
                        labels=cd.revision.labels,
                    ),
                    traffic=[
                        TrafficTarget(revision=k, percent=v) for k, v in cd.traffic.items() if v > 0
                    ],
                )
            )
        svc.timeout_next_update = bundle.spec.run_admin_timeout
        self._save()

    # -- port ---------------------------------------------------------------

    def _service(self, service: ServiceRef) -> FakeService:
        try:
            svc = self.services[self.key(service)]
        except KeyError:
            raise EtagMismatch(f"service {self.key(service)} not found") from None
        now = self.clock.now()
        for d in [d for d in svc.scheduled if d.at <= now]:
            svc.scheduled.remove(d)
            self._write(svc, d.traffic, extra_revision=d.revision)
        return svc

    def _write(
        self,
        svc: FakeService,
        traffic: list[TrafficTarget],
        extra_revision: RevisionInfo | None = None,
    ) -> None:
        snap = svc.snapshot
        revisions = list(snap.revisions)
        if extra_revision is not None:
            revisions.append(extra_revision)
        svc.snapshot = ServiceSnapshot(
            name=snap.name,
            etag=f"etag-{uuid.uuid4().hex[:8]}",
            generation=snap.generation + 1,
            traffic=[t for t in traffic if t.percent > 0],
            revisions=revisions,
        )
        self._save()

    async def get_service(self, service: ServiceRef) -> ServiceSnapshot:
        self.calls.append("get_service")
        return self._service(service).snapshot

    async def update_traffic(
        self, service: ServiceRef, traffic: list[TrafficTarget], etag: str
    ) -> Operation:
        self.calls.append("update_traffic")
        svc = self._service(service)
        if etag != svc.snapshot.etag:
            raise EtagMismatch(f"etag {etag} is stale (now {svc.snapshot.etag})")
        known = {r.name for r in svc.snapshot.revisions}
        unknown = [t.revision for t in traffic if t.percent > 0 and t.revision not in known]
        if unknown:
            raise EtagMismatch(f"unknown revisions {unknown}")
        self._write(svc, traffic)
        svc.updates += 1
        op = Operation(name=f"operations/fake-{uuid.uuid4().hex[:12]}", done=True)
        self.operations[op.name] = op
        self._save()
        if svc.timeout_next_update:
            svc.timeout_next_update = False
            self._save()
            raise RunAdminTimeout("update_traffic timed out (injected; the change applied)")
        return op

    async def wait_operation(self, name: str, timeout_s: float) -> Operation:
        self.calls.append("wait_operation")
        return await self.get_operation(name)

    async def get_operation(self, name: str) -> Operation:
        self.calls.append("get_operation")
        op = self.operations.get(name)
        if op is None:
            # Like Cloud Run (NotFound) and the simulator (404) for an unknown operation.
            raise RunAdminError(f"operation {name} not found")
        return op

    # -- persistence ----------------------------------------------------------

    def _save(self) -> None:
        if self._state_file is None:
            return
        data = {
            "services": {
                k: {
                    "snapshot": v.snapshot.model_dump(mode="json"),
                    "scheduled": [
                        {
                            "at": d.at.isoformat(),
                            "revision": d.revision.model_dump(mode="json"),
                            "traffic": [t.model_dump() for t in d.traffic],
                        }
                        for d in v.scheduled
                    ],
                    "timeout_next_update": v.timeout_next_update,
                    "updates": v.updates,
                }
                for k, v in self.services.items()
            },
            "operations": {
                k: {"name": o.name, "done": o.done, "error": o.error}
                for k, o in self.operations.items()
            },
        }
        tmp = self._state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(self._state_file)

    def _load(self) -> None:
        if self._state_file is None or not self._state_file.exists():
            return
        data = json.loads(self._state_file.read_text())
        for k, v in data.get("services", {}).items():
            self.services[k] = FakeService(
                snapshot=ServiceSnapshot.model_validate(v["snapshot"]),
                scheduled=[
                    ScheduledDeploy(
                        at=datetime.fromisoformat(d["at"]),
                        revision=RevisionInfo.model_validate(d["revision"]),
                        traffic=[TrafficTarget.model_validate(t) for t in d["traffic"]],
                    )
                    for d in v.get("scheduled", [])
                ],
                timeout_next_update=v.get("timeout_next_update", False),
                updates=v.get("updates", 0),
            )
        for k, o in data.get("operations", {}).items():
            self.operations[k] = Operation(name=o["name"], done=o["done"], error=o["error"])
