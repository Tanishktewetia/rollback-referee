"""The simulated Cloud Run region: load balancer, telemetry, Run Admin, probes, alerting.

Routes (one process, ``uvicorn --factory rr_sim.cloud.app:app``):

- ``POST /run/{project}/{service}/checkout``: the service URL. The load balancer picks a
  revision by the weighted traffic split and forwards to that revision's checkout app.
- ``POST /run/{project}/{service}/r/{revision}/checkout``: a revision tag URL.
- ``/v2/telemetry/...``: per-revision 1-minute series, error groups, revision history,
  probe results (read by ``rr_telemetry.sim.SimTelemetry``).
- ``/v2/admin/...`` and ``/v2/operations/...``: service snapshot, etag-conditioned
  traffic updates, long-running operations (read by ``SimRunAdmin``).
- ``/control/...``: create services, deploy commits, set customer load, inject faults.

Background loops:

- probes every ``PROBE_INTERVAL_S``: the real ``CheckoutProbe`` against the service URL
  (recorded with ``revision=None``, as the production probe job logs it) and against
  the tag URL of every revision currently serving traffic.
- alerting every ``ALERT_INTERVAL_S``, the way a Cloud Monitoring ratio policy would:
  open when the 5xx ratio is above 2% in each of the last 2 complete minutes visible
  after the ingestion delay; close after 3 clean minutes. Each notification is a
  Pub/Sub push (schema 1.2) to ``ALERT_PUSH_URL``, retried with the same message ID
  until acknowledged, like Pub/Sub redelivery.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import random
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from rr_sim.cloud.model import (
    MINUTE,
    Behavior,
    Bucket,
    Operation,
    SimService,
    build_revision,
    minute_of,
    now_utc,
)
from rr_telemetry.probes import CheckoutProbe

log = logging.getLogger("rr_sim.cloud")

PROBE_INTERVAL_S = float(os.environ.get("SIM_PROBE_INTERVAL_S", "20"))
ALERT_INTERVAL_S = float(os.environ.get("SIM_ALERT_INTERVAL_S", "10"))
# Metrics become readable this long after a minute closes (Cloud Monitoring: up to ~3 min).
RUN_TOKEN = secrets.token_hex(3)  # makes alert incident IDs unique across restarts
INGEST_DELAY = timedelta(seconds=float(os.environ.get("SIM_INGEST_DELAY_S", "45")))
ALERT_RATIO = 0.02
ALERT_CLEAR_RATIO = 0.01
OPERATION_DELAY = timedelta(seconds=float(os.environ.get("SIM_OPERATION_DELAY_S", "2")))
LATE_ANSWER_S = 40.0  # how long a "timed out" update takes to answer


# ---------------------------------------------------------------- request bodies


class BehaviorIn(BaseModel):
    fault_rate: float = Field(default=0.0, ge=0, le=1)
    fault_message: str = "injected fault"
    payments_api_key: str = "sim-key-1"

    def to_behavior(self) -> Behavior:
        return Behavior(self.fault_rate, self.fault_message, self.payments_api_key)


class CommitIn(BaseModel):
    commit: str = Field(default_factory=lambda: secrets.token_hex(20))
    message: str = "release"
    author: str = "ci-bot"
    behavior: BehaviorIn = Field(default_factory=BehaviorIn)
    labels: dict[str, str] = Field(default_factory=dict)


class ServiceIn(BaseModel):
    project: str
    region: str = "us-central1"
    name: str = "checkout"
    rps: float = Field(default=2.0, ge=0)
    baseline: CommitIn = Field(default_factory=CommitIn)
    backfill_minutes: int = Field(default=0, ge=0, le=180)


class DeployIn(CommitIn):
    percent: int | None = Field(default=None, ge=1, le=100)
    traffic: dict[str, int] | None = None  # "@new" names the revision being deployed


class DependencyIn(BaseModel):
    error_rate: float | None = Field(default=None, ge=0, le=1)
    expected_api_key: str | None = None


class FaultsIn(BaseModel):
    telemetry_down: bool | None = None
    gap_from: datetime | None = None
    gap_to: datetime | None = None
    timeout_next_update: bool | None = None
    fail_next_update: bool | None = None


class PatchIn(BaseModel):
    rps: float | None = Field(default=None, ge=0)
    dependency: DependencyIn | None = None
    faults: FaultsIn | None = None


class SplitIn(BaseModel):
    traffic: dict[str, int]


class TrafficIn(BaseModel):
    etag: str
    traffic: list[dict[str, Any]]


# ---------------------------------------------------------------- the region


class Region:
    def __init__(self, alert_push_url: str | None) -> None:
        self.services: dict[str, SimService] = {}
        self.by_url: dict[tuple[str, str], SimService] = {}
        self.operations: dict[str, Operation] = {}
        self.alert_push_url = alert_push_url
        self.rng = random.Random()  # noqa: S311 - traffic split and synthetic history
        self.self_client: httpx.AsyncClient | None = None
        self.push_client = httpx.AsyncClient(timeout=10.0)
        self.tasks: set[asyncio.Task[None]] = set()

    def get(self, project: str, region: str, name: str) -> SimService:
        svc = self.services.get(f"{project}/{region}/{name}")
        if svc is None:
            raise HTTPException(404, f"service {project}/{region}/{name} not found")
        return svc

    def by_path(self, project: str, name: str) -> SimService:
        svc = self.by_url.get((project, name))
        if svc is None:
            raise HTTPException(404, f"no service {name} in {project}")
        return svc

    # ------------------------------------------------------------ control

    def create(self, body: ServiceIn) -> SimService:
        key = f"{body.project}/{body.region}/{body.name}"
        if key in self.services:
            raise HTTPException(409, f"{key} exists")
        now = now_utc()
        svc = SimService(
            project=body.project, region=body.region, name=body.name, rps=body.rps, created_at=now
        )
        born = now - timedelta(minutes=body.backfill_minutes) - timedelta(days=1)
        rev = self._revision(svc, body.baseline, born)
        svc.set_traffic({rev.name: 100}, born)
        if body.backfill_minutes:
            self._backfill(svc, rev.name, body.backfill_minutes, now)
        self.services[key] = svc
        self.by_url[(body.project, body.name)] = svc
        return svc

    def _revision(self, svc: SimService, c: CommitIn, at: datetime) -> Any:
        rev = build_revision(
            svc,
            name=svc.next_revision_name(),
            created_at=at,
            commit=c.commit,
            message=c.message,
            author=c.author,
            behavior=c.behavior.to_behavior(),
            labels=c.labels,
        )
        svc.revisions[rev.name] = rev
        return rev

    def _backfill(self, svc: SimService, revision: str, minutes: int, now: datetime) -> None:
        """Synthetic history for the baseline revision, so a run need not wait 30 minutes.

        Counts follow the service's configured load and the revision's fault rate; the
        state endpoint reports ``backfilled_until`` so results can say which minutes
        were synthetic.
        """
        fault = svc.revisions[revision].behavior.fault_rate
        start = minute_of(now) - timedelta(minutes=minutes)
        probes_per_min = 2 * 60 / PROBE_INTERVAL_S
        for i in range(minutes):
            m = start + timedelta(minutes=i)
            mean = svc.rps * 60 + probes_per_min
            n = max(1, round(self.rng.gauss(mean, mean**0.5)))
            errors = sum(1 for _ in range(n) if self.rng.random() < fault)
            svc.buckets[(revision, m)] = Bucket(
                requests=n,
                errors=errors,
                latencies=[max(3.0, self.rng.gauss(18, 4)) for _ in range(min(n, 200))],
            )
        svc.backfilled_until = minute_of(now)

    def deploy(self, svc: SimService, body: DeployIn) -> str:
        now = now_utc()
        rev = self._revision(svc, body, now)
        if body.traffic:
            split = {(rev.name if k == "@new" else k): v for k, v in body.traffic.items()}
        else:
            pct = body.percent or 100
            stable = svc.stable_revision()
            split = {rev.name: pct}
            if pct < 100 and stable:
                split[stable] = 100 - pct
        try:
            svc.set_traffic(split, now)
        except (ValueError, KeyError) as exc:
            del svc.revisions[rev.name]
            raise HTTPException(400, str(exc)) from exc
        return str(rev.name)

    # ------------------------------------------------------------ data plane

    async def serve(self, svc: SimService, revision: str, body: bytes) -> Response:
        rev = svc.revisions.get(revision)
        if rev is None:
            raise HTTPException(404, f"no revision {revision}")
        at = now_utc()
        started = time.perf_counter()
        try:
            resp = await rev.client.post(
                "/checkout", content=body, headers={"content-type": "application/json"}
            )
            status, content = resp.status_code, resp.content
        except httpx.HTTPError:
            status, content = 503, b'{"error":"upstream connect error"}'
        latency_ms = (time.perf_counter() - started) * 1000
        error = None
        if status >= 500:
            with contextlib.suppress(ValueError, AttributeError):
                error = str(json.loads(content).get("error"))
        svc.record(revision, at, status, latency_ms, error)
        return Response(
            content, status, media_type="application/json", headers={"x-sim-revision": revision}
        )

    # ------------------------------------------------------------ telemetry

    def visible(self, minute: datetime, now: datetime) -> bool:
        return minute + MINUTE + INGEST_DELAY <= now

    def series(self, svc: SimService, start: datetime, end: datetime) -> list[dict[str, Any]]:
        now = now_utc()
        by_rev: dict[str, list[dict[str, Any]]] = {}
        for (rev, m), b in sorted(svc.buckets.items(), key=lambda kv: kv[0][1]):
            if not (start <= m < end) or not self.visible(m, now) or m in svc.faults.gap_minutes:
                continue
            if b.requests == 0:  # Cloud Monitoring writes no point for an idle minute
                continue
            by_rev.setdefault(rev, []).append(
                {
                    "start": m.isoformat(),
                    "end": (m + MINUTE).isoformat(),
                    "requests": b.requests,
                    "errors_5xx": b.errors,
                    "latency_p95_ms": round(p, 1) if (p := b.p95()) is not None else None,
                }
            )
        fresh = end + timedelta(minutes=3) <= now
        return [{"revision": r, "points": pts, "fresh": fresh} for r, pts in by_rev.items()]

    def error_groups(
        self, svc: SimService, start: datetime, end: datetime, revision: str | None
    ) -> list[dict[str, Any]]:
        groups: dict[tuple[str, str], dict[str, Any]] = {}
        for (rev, msg, m), count in svc.errors.items():
            if not (start <= m < end) or (revision and rev != revision):
                continue
            g = groups.setdefault(
                (rev, msg),
                {"fingerprint": msg[:120], "count": 0, "revision": rev, "example": msg, "fs": m},
            )
            g["count"] += count
            g["fs"] = min(g["fs"], m)
        out = []
        for g in sorted(groups.values(), key=lambda g: -g["count"]):
            g["first_seen"] = g.pop("fs").isoformat()
            out.append(g)
        return out

    def history(self, svc: SimService, until: datetime) -> dict[str, Any]:
        return {
            "revisions": [
                r.info()
                for r in sorted(svc.revisions.values(), key=lambda r: r.created_at)
                if r.created_at <= until
            ],
            "traffic_changes": [
                {
                    "at": at.isoformat(),
                    "traffic": [{"revision": k, "percent": v} for k, v in split.items()],
                }
                for at, split in svc.traffic_changes
                if at <= until
            ],
            "current_traffic": [{"revision": k, "percent": v} for k, v in svc.traffic.items()],
            "etag": svc.etag,
        }

    # ------------------------------------------------------------ admin

    async def update_traffic(self, svc: SimService, body: TrafficIn) -> dict[str, Any]:
        if body.etag != svc.etag:
            raise HTTPException(412, f"etag {body.etag} is stale (now {svc.etag})")
        if svc.faults.fail_next_update:
            svc.faults.fail_next_update = False
            raise HTTPException(500, "internal error (injected)")
        split = {str(t["revision"]): int(t["percent"]) for t in body.traffic}
        try:
            svc.set_traffic(split, now_utc())
        except (ValueError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc
        svc.updates += 1
        op = Operation(
            name=f"operations/sim-{uuid.uuid4().hex[:12]}", done_at=now_utc() + OPERATION_DELAY
        )
        self.operations[op.name] = op
        if svc.faults.timeout_next_update:
            svc.faults.timeout_next_update = False
            await asyncio.sleep(LATE_ANSWER_S)  # applied, but the caller gave up waiting
        return {"name": op.name, "done": False, "error": None}

    # ------------------------------------------------------------ background

    async def probe_loop(self) -> None:
        while True:
            await asyncio.sleep(PROBE_INTERVAL_S)
            for svc in list(self.services.values()):
                await self._probe(svc)

    async def _probe(self, svc: SimService) -> None:
        assert self.self_client is not None
        base = f"/run/{svc.project}/{svc.name}"

        def url(revision: str) -> str:
            return f"http://sim{base}/r/{revision}" if revision else f"http://sim{base}"

        probe = CheckoutProbe(url, self.self_client)
        targets: list[str | None] = [None, *[r for r, p in svc.traffic.items() if p > 0]]
        for revision in targets:
            try:
                svc.probes.append(await probe.run_once(revision))
            except Exception:  # a probe failing to run is not a probe result
                log.exception("probe crashed")
        if len(svc.probes) > 5000:
            del svc.probes[:1000]

    async def alert_loop(self) -> None:
        while True:
            await asyncio.sleep(ALERT_INTERVAL_S)
            now = now_utc()
            for svc in list(self.services.values()):
                self._evaluate_alert(svc, now)

    def _evaluate_alert(self, svc: SimService, now: datetime) -> None:
        last_visible = minute_of(now - INGEST_DELAY) - MINUTE
        recent = [svc.minute_totals(last_visible - i * MINUTE) for i in range(3)]

        def ratio(t: tuple[int, int]) -> float | None:
            return t[1] / t[0] if t[0] else None

        a = svc.alert
        if a.open_incident is None:
            rates = [ratio(t) for t in recent[:2]]
            if all(r is not None and r > ALERT_RATIO for r in rates):
                a.counter += 1
                # Cloud Monitoring incident IDs are globally unique. A per-process token
                # keeps them unique when the simulator restarts against the same database.
                a.open_incident = f"0.{svc.project}-{RUN_TOKEN}-{a.counter}"
                a.opened_at = now
                self._notify(svc, "open", now)
        else:
            rates = [ratio(t) for t in recent]
            if all(r is not None and r < ALERT_CLEAR_RATIO for r in rates):
                self._notify(svc, "closed", now)
                a.open_incident = None

    def _notify(self, svc: SimService, state: str, now: datetime) -> None:
        a = svc.alert
        assert a.open_incident is not None and a.opened_at is not None
        body = {
            "version": "1.2",
            "incident": {
                "incident_id": a.open_incident,
                "scoping_project_id": svc.project,
                "resource": {
                    "type": "cloud_run_revision",
                    "labels": {
                        "service_name": svc.name,
                        "location": svc.region,
                        "project_id": svc.project,
                    },
                },
                "started_at": int(a.opened_at.timestamp()),
                "ended_at": int(now.timestamp()) if state == "closed" else None,
                "state": state,
                "policy_name": "checkout 5xx ratio",
                "condition_name": "5xx ratio above 2% for 2 minutes",
                "summary": f"{svc.name} 5xx ratio above 2% for 2 minutes",
                "severity": "Critical",
                "policy_user_labels": {"symptom": "5xx_spike"},
            },
        }
        message_id = str(self.rng.getrandbits(53))
        envelope = {
            "message": {
                "data": base64.b64encode(json.dumps(body).encode()).decode(),
                "messageId": message_id,
                "publishTime": now.isoformat(),
            },
            "subscription": "projects/sim/subscriptions/rr-alerts",
        }
        a.sent.append({"state": state, "incident_id": a.open_incident, "at": now.isoformat()})
        log.info("alert %s %s %s", state, svc.key, a.open_incident)
        task = asyncio.create_task(self._push(envelope))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _push(self, envelope: dict[str, Any]) -> None:
        """Deliver until acknowledged (2xx), backing off like Pub/Sub push does."""
        if not self.alert_push_url:
            return
        delay = 1.0
        for _ in range(40):
            try:
                resp = await self.push_client.post(self.alert_push_url, json=envelope)
                if resp.status_code < 300:
                    return
                log.warning("alert push got HTTP %s; will redeliver", resp.status_code)
            except httpx.HTTPError as exc:
                log.warning("alert push failed (%s); will redeliver", type(exc).__name__)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)


def _service_state(region: Region, svc: SimService) -> dict[str, Any]:
    now = now_utc()
    minutes = []
    for i in range(15, 0, -1):
        m = minute_of(now) - i * MINUTE
        req, err = svc.minute_totals(m)
        minutes.append({"minute": m.isoformat(), "requests": req, "errors": err})
    return {
        "key": svc.key,
        "service": svc.snapshot(),
        "rps": svc.rps,
        "updates": svc.updates,
        "alerts": svc.alert.sent,
        "alert_open": svc.alert.open_incident,
        "minutes": minutes,
        "backfilled_until": svc.backfilled_until.isoformat() if svc.backfilled_until else None,
        "dependency": {"error_rate": svc.dependency.error_rate},
        "traffic_changes": [
            {"at": at.isoformat(), "traffic": split} for at, split in svc.traffic_changes
        ],
        "probes": [p.model_dump(mode="json") for p in svc.probes[-12:]],
    }


def create_app(alert_push_url: str | None = None) -> FastAPI:
    region = Region(alert_push_url or os.environ.get("ALERT_PUSH_URL") or None)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        region.self_client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://sim", timeout=15.0
        )
        loops = [asyncio.create_task(region.probe_loop()), asyncio.create_task(region.alert_loop())]
        yield
        for t in loops:
            t.cancel()
        await region.push_client.aclose()

    app = FastAPI(title="simulated Cloud Run region", lifespan=lifespan)
    app.state.region = region

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "services": len(region.services)}

    # ------------------------------------------------------------ data plane
    @app.post("/run/{project}/{name}/checkout")
    async def service_url(project: str, name: str, request: Request) -> Response:
        svc = region.by_path(project, name)
        if not svc.traffic:
            raise HTTPException(503, "no revision is serving")
        return await region.serve(svc, svc.pick_revision(region.rng), await request.body())

    @app.post("/run/{project}/{name}/r/{revision}/checkout")
    async def tag_url(project: str, name: str, revision: str, request: Request) -> Response:
        return await region.serve(region.by_path(project, name), revision, await request.body())

    # ------------------------------------------------------------ control
    @app.post("/control/services", status_code=201)
    async def create_service(body: ServiceIn) -> dict[str, Any]:
        return _service_state(region, region.create(body))

    @app.get("/control/services/{project}/{loc}/{name}")
    async def service_state(project: str, loc: str, name: str) -> dict[str, Any]:
        return _service_state(region, region.get(project, loc, name))

    @app.post("/control/services/{project}/{loc}/{name}/deploy")
    async def deploy(project: str, loc: str, name: str, body: DeployIn) -> dict[str, Any]:
        svc = region.get(project, loc, name)
        rev = region.deploy(svc, body)
        return {"revision": rev, **_service_state(region, svc)}

    @app.post("/control/services/{project}/{loc}/{name}/traffic")
    async def manual_traffic(project: str, loc: str, name: str, body: SplitIn) -> dict[str, Any]:
        """A person moving traffic by hand (not counted as a Run Admin API write)."""
        svc = region.get(project, loc, name)
        try:
            svc.set_traffic(body.traffic, now_utc())
        except (ValueError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return _service_state(region, svc)

    @app.patch("/control/services/{project}/{loc}/{name}")
    async def patch(project: str, loc: str, name: str, body: PatchIn) -> dict[str, Any]:
        svc = region.get(project, loc, name)
        if body.rps is not None:
            svc.rps = body.rps
        if body.dependency:
            if body.dependency.error_rate is not None:
                svc.dependency.error_rate = body.dependency.error_rate
            if body.dependency.expected_api_key is not None:
                svc.dependency.expected_api_key = body.dependency.expected_api_key
        if body.faults:
            f = body.faults
            if f.telemetry_down is not None:
                svc.faults.telemetry_down = f.telemetry_down
            if f.timeout_next_update is not None:
                svc.faults.timeout_next_update = f.timeout_next_update
            if f.fail_next_update is not None:
                svc.faults.fail_next_update = f.fail_next_update
            if f.gap_from and f.gap_to:
                m = minute_of(f.gap_from)
                while m < f.gap_to:
                    svc.faults.gap_minutes.add(m)
                    m += MINUTE
        return _service_state(region, svc)

    @app.get("/control/targets")
    async def targets() -> list[dict[str, Any]]:
        return [
            {"path": f"/run/{s.project}/{s.name}/checkout", "rps": s.rps}
            for s in region.services.values()
            if s.rps > 0
        ]

    # ------------------------------------------------------------ telemetry
    def readable(project: str, loc: str, name: str) -> SimService:
        svc = region.get(project, loc, name)
        if svc.faults.telemetry_down:
            raise HTTPException(503, "telemetry backend unavailable (injected)")
        return svc

    @app.get("/v2/telemetry/{project}/{loc}/{name}/series")
    async def series(
        project: str, loc: str, name: str, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        return region.series(readable(project, loc, name), start, end)

    @app.get("/v2/telemetry/{project}/{loc}/{name}/errors")
    async def errors(
        project: str, loc: str, name: str, start: datetime, end: datetime, revision: str = ""
    ) -> list[dict[str, Any]]:
        return region.error_groups(readable(project, loc, name), start, end, revision or None)

    @app.get("/v2/telemetry/{project}/{loc}/{name}/history")
    async def history(
        project: str, loc: str, name: str, since: datetime, until: datetime
    ) -> dict[str, Any]:
        return region.history(readable(project, loc, name), until)

    @app.get("/v2/telemetry/{project}/{loc}/{name}/probes")
    async def probes(
        project: str, loc: str, name: str, start: datetime, end: datetime, revision: str = ""
    ) -> list[dict[str, Any]]:
        svc = readable(project, loc, name)
        return [
            p.model_dump(mode="json")
            for p in svc.probes
            if start <= p.at < end and (not revision or p.revision == revision)
        ]

    # ------------------------------------------------------------ admin
    @app.get("/v2/admin/{project}/{loc}/{name}")
    async def get_service(project: str, loc: str, name: str) -> dict[str, Any]:
        return region.get(project, loc, name).snapshot()

    @app.post("/v2/admin/{project}/{loc}/{name}/traffic")
    async def update_traffic(project: str, loc: str, name: str, body: TrafficIn) -> dict[str, Any]:
        return await region.update_traffic(region.get(project, loc, name), body)

    @app.get("/v2/operations/{op}")
    async def get_operation(op: str) -> dict[str, Any]:
        o = region.operations.get(f"operations/{op}")
        if o is None:
            raise HTTPException(404, "operation not found")
        return {"name": o.name, "done": now_utc() >= o.done_at, "error": o.error}

    return app


def app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    return create_app()
