"""Load and chaos suite against the simulation stack: ``python -m rr_sim.load``.

Pass thresholds are fixed here, before any run (``THRESHOLDS``). Each test prints its
numbers and a verdict; results go to ``sim/results/<date>-load.{json,md}``.

1. ``storm``: a Pub/Sub alert storm through the edge load balancer. Every open message
   is delivered 3 times with the same message ID (redelivery), a share of incidents
   get their close *before* their open, and one worker is killed mid-drain. Checks:
   intake latency and errors, exactly one incident per alert key, one alert event per
   message ID, one investigation per incident, and that 3 workers drain the queue.
2. ``reads``: many concurrent operators reading the incident list, details and
   timelines through the edge (2 API replicas). Checks error rate and p95/p99.
3. ``api_failover``: read load while one API replica is killed and started again.
4. ``pg_restart``: read load while Postgres restarts. Checks that the API, workers and
   executors recover on their own and a new alert is investigated afterwards.

Run the storm with ``SIM_MODEL=replay`` workers so it measures the pipeline, not the
model (no recorded output exists for storm incidents, so each takes the fallback path).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import random
import statistics
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text

from rr_db.engine import make_engine, make_sessionmaker, transaction
from rr_sim.director.clients import RefereeClient
from rr_sim.director.run import register, write_results

THRESHOLDS: dict[str, float] = {
    "storm_intake_error_rate": 0.0,  # every push answered 2xx (acknowledged)
    "storm_intake_p95_ms": 1500.0,
    "storm_drain_s": 600.0,  # all investigations finished, with a worker killed midway
    "reads_error_rate": 0.0,
    "reads_p95_ms": 800.0,
    "reads_p99_ms": 2000.0,
    "failover_error_rate": 0.01,  # edge retries the other replica
    "pg_recovery_s": 45.0,  # first successful read after Postgres is back
}


@dataclass
class Result:
    name: str
    passed: bool
    numbers: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


@dataclass
class Sampler:
    latencies: list[float] = field(default_factory=list)
    codes: dict[int, int] = field(default_factory=dict)
    failures: int = 0
    timeline: list[tuple[float, bool]] = field(default_factory=list)

    def add(self, started: float, code: int | None) -> None:
        now = time.perf_counter()
        ok = code is not None and code < 500
        self.timeline.append((now, ok))
        if code is None:
            self.failures += 1
            return
        self.codes[code] = self.codes.get(code, 0) + 1
        self.latencies.append((now - started) * 1000)

    @property
    def total(self) -> int:
        return sum(self.codes.values()) + self.failures

    @property
    def errors(self) -> int:
        return self.failures + sum(n for c, n in self.codes.items() if c >= 500)

    def pct(self, q: float) -> float:
        if not self.latencies:
            return 0.0
        lat = sorted(self.latencies)
        return lat[min(len(lat) - 1, int(len(lat) * q))]

    def summary(self, seconds: float) -> dict[str, Any]:
        return {
            "requests": self.total,
            "rps": round(self.total / seconds, 1) if seconds else 0,
            "errors": self.errors,
            "error_rate": round(self.errors / self.total, 4) if self.total else 0,
            "p50_ms": round(self.pct(0.50), 1),
            "p95_ms": round(self.pct(0.95), 1),
            "p99_ms": round(self.pct(0.99), 1),
            "max_ms": round(max(self.latencies), 1) if self.latencies else 0,
            "mean_ms": round(statistics.fmean(self.latencies), 1) if self.latencies else 0,
            "codes": dict(sorted(self.codes.items())),
        }


def docker(*args: str) -> str:
    out = subprocess.run(  # noqa: S603 - fixed docker CLI commands
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    return (out.stdout + out.stderr).strip()


K6_DIR = Path(__file__).resolve().parents[2] / "k6"  # sim/k6
K6_IMAGE = "grafana/k6:1.4.2"


def k6(script: str, **env: str | int) -> dict[str, Any]:
    """Run a k6 script inside the compose network and return its numbers.

    The Python client is fine for correctness, but at 100 concurrent connections httpx and
    Docker Desktop's host port forwarding add their own queueing, so latency is measured
    with k6 next to the edge instead (see sim/README.md).
    """
    (K6_DIR / "out").mkdir(exist_ok=True)
    summary = f"out/{script}-{uuid.uuid4().hex[:6]}.json"
    args = ["run", "--rm", "--network", "rr-sim_default", "-v", f"{K6_DIR}:/k6"]
    for k, v in env.items():
        args += ["-e", f"{k}={v}"]
    args += [K6_IMAGE, "run", "--quiet", "--summary-export", f"/k6/{summary}", f"/k6/{script}.js"]
    out = docker(*args)
    path = K6_DIR / summary
    if not path.exists():
        raise SystemExit(f"k6 produced no summary:\n{out[-2000:]}")
    m = json.loads(path.read_text())["metrics"]
    dur, failed, reqs = m["http_req_duration"], m["http_req_failed"], m["http_reqs"]
    errors = int(failed.get("passes", 0))  # a Rate's passes are the true values: failures
    return {
        "sender": "k6",
        "requests": int(reqs["count"]),
        "rps": round(reqs["rate"], 1),
        "errors": errors,
        "error_rate": round(errors / reqs["count"], 4) if reqs["count"] else 0,
        "p50_ms": round(dur["med"], 1),
        "p95_ms": round(dur["p(95)"], 1),
        "p99_ms": round(dur["p(99)"], 1),
        "max_ms": round(dur["max"], 1),
        "mean_ms": round(dur["avg"], 1),
    }


async def scalar(database_url: str, sql: str, **params: Any) -> int:
    engine = make_engine(database_url)
    try:
        async with transaction(make_sessionmaker(engine)) as s:
            return int((await s.execute(text(sql), params)).scalar_one())
    finally:
        await engine.dispose()


# ---------------------------------------------------------------- storm


def push(project: str, key: str, state: str, message_id: str) -> dict[str, Any]:
    now = int(time.time())
    body = {
        "version": "1.2",
        "incident": {
            "incident_id": key,
            "scoping_project_id": project,
            "resource": {
                "type": "cloud_run_revision",
                "labels": {
                    "service_name": "checkout",
                    "location": "us-central1",
                    "project_id": project,
                },
            },
            "started_at": now - 120,
            "ended_at": now if state == "closed" else None,
            "state": state,
            "policy_name": "checkout 5xx ratio",
            "summary": "checkout 5xx ratio above 2% for 2 minutes",
            "severity": "Critical",
            "policy_user_labels": {"symptom": "5xx_spike"},
        },
    }
    return {
        "message": {
            "data": base64.b64encode(json.dumps(body).encode()).decode(),
            "messageId": message_id,
            "publishTime": datetime.now(UTC).isoformat(),
        },
        "subscription": "projects/sim/subscriptions/rr-alerts",
    }


async def python_send(
    edge: str, messages: list[dict[str, Any]], concurrency: int
) -> tuple[dict[str, Any], float]:
    sampler = Sampler()
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    for m in messages:
        queue.put_nowait(m)
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(base_url=edge, timeout=30.0, limits=limits) as http:

        async def one_sender() -> None:
            while not queue.empty():
                m = queue.get_nowait()
                started = time.perf_counter()
                try:
                    resp = await http.post("/internal/alerts/pubsub", json=m)
                    sampler.add(started, resp.status_code)
                except httpx.HTTPError:
                    sampler.add(started, None)

        t0 = time.perf_counter()
        await asyncio.gather(*(one_sender() for _ in range(concurrency)))
        intake_s = time.perf_counter() - t0
    return {"sender": "python", **sampler.summary(intake_s)}, intake_s


async def storm(
    edge: str,
    database_url: str,
    *,
    services: int,
    per_service: int,
    concurrency: int,
    sender: str = "python",
) -> Result:
    run = uuid.uuid4().hex[:6]
    projects = [f"storm-{run}-{i:02d}" for i in range(services)]
    await register(database_url, projects)
    rng = random.Random(7)  # noqa: S311 - load shape only
    messages: list[dict[str, Any]] = []
    keys = []
    closed_first = 0
    for p in projects:
        for k in range(per_service):
            key = f"0.{p}-{k}"
            keys.append(key)
            # IDs are unique per run: intake rightly drops a message ID it has already stored,
            # so a fixed seed here would make a second run a pure no-op.
            open_id = f"{run}-{len(keys)}-open"
            opens = [push(p, key, "open", open_id) for _ in range(3)]  # redelivered twice
            if rng.random() < 0.15:
                closed_first += 1
                messages.append(push(p, key, "closed", f"{run}-{len(keys)}-close"))
            messages.extend(opens)
    rng.shuffle(messages)
    # Closes must stay ahead of their opens for the out-of-order case to mean anything.
    messages.sort(key=lambda m: 0 if b"closed" in base64.b64decode(m["message"]["data"]) else 1)

    if sender == "k6":
        (K6_DIR / "out").mkdir(exist_ok=True)
        (K6_DIR / "out" / f"storm-{run}.json").write_text(json.dumps(messages))
        summary = await asyncio.to_thread(
            k6, "storm", MESSAGES=f"/k6/out/storm-{run}.json", CONCURRENCY=concurrency
        )
        intake_s = summary["requests"] / summary["rps"] if summary["rps"] else 0.0
    else:
        summary, intake_s = await python_send(edge, messages, concurrency)

    like = f"storm-{run}-%"
    drain_start = time.perf_counter()
    killed = False
    notes: list[str] = []
    pending = -1
    while time.perf_counter() - drain_start < THRESHOLDS["storm_drain_s"]:
        pending = await scalar(
            database_url,
            "SELECT count(*) FROM jobs j JOIN incidents i ON i.id = j.aggregate_id "
            "JOIN services s ON s.id = i.service_id "
            # Investigations are the storm's work. Verification jobs for alerts that closed
            # first poll for up to 13 minutes by design, so they are not a backlog.
            "WHERE s.project LIKE :like AND j.type = 'investigate' "
            "AND j.status IN ('pending','running')",
            like=like,
        )
        if not killed and time.perf_counter() - drain_start > 5:
            notes.append(f"killed rr-sim-worker-3 mid-drain: {docker('kill', 'rr-sim-worker-3')}")
            killed = True
            await asyncio.sleep(20)
            notes.append(f"started it again: {docker('start', 'rr-sim-worker-3')}")
        if pending == 0:
            break
        await asyncio.sleep(2)
    drain_s = time.perf_counter() - drain_start

    queries = {
        "incidents": (
            "SELECT count(*) FROM incidents i JOIN services s ON s.id = i.service_id "
            "WHERE s.project LIKE :like"
        ),
        "duplicate_incident_keys": (
            "SELECT count(*) FROM (SELECT i.provider_incident_key FROM incidents i "
            "JOIN services s ON s.id = i.service_id WHERE s.project LIKE :like "
            "GROUP BY 1 HAVING count(*) > 1) d"
        ),
        "alert_events": (
            "SELECT count(*) FROM alert_events WHERE provider_incident_key LIKE :key_like"
        ),
        "investigations": (
            "SELECT count(*) FROM investigations v JOIN incidents i ON i.id = v.incident_id "
            "JOIN services s ON s.id = i.service_id WHERE s.project LIKE :like"
        ),
        "unfinished_investigations": (
            "SELECT count(*) FROM investigations v JOIN incidents i ON i.id = v.incident_id "
            "JOIN services s ON s.id = i.service_id WHERE s.project LIKE :like "
            "AND v.status NOT IN ('completed','failed')"
        ),
        "failed_jobs": (
            "SELECT count(*) FROM jobs j JOIN incidents i ON i.id = j.aggregate_id "
            "JOIN services s ON s.id = i.service_id WHERE s.project LIKE :like "
            "AND j.status = 'failed'"
        ),
    }
    counts = {
        name: await scalar(database_url, sql, like=like, key_like=f"0.{like}")
        for name, sql in queries.items()
    }
    counts |= {
        "pending_jobs_at_end": pending,
    }
    unique_messages = len({m["message"]["messageId"] for m in messages})
    passed = (
        summary["error_rate"] <= THRESHOLDS["storm_intake_error_rate"]
        and summary["p95_ms"] <= THRESHOLDS["storm_intake_p95_ms"]
        and counts["incidents"] == len(keys)
        and counts["duplicate_incident_keys"] == 0
        and counts["alert_events"] == unique_messages
        and counts["investigations"] == len(keys)
        and counts["unfinished_investigations"] == 0
        and counts["failed_jobs"] == 0
        and pending == 0
    )
    return Result(
        "storm",
        passed,
        {
            "pushes": len(messages),
            "unique_messages": unique_messages,
            "alert_keys": len(keys),
            "closed_before_open": closed_first,
            "intake_seconds": round(intake_s, 1),
            "intake": summary,
            "drain_seconds": round(drain_s, 1),
            **counts,
        },
        notes,
    )


# ---------------------------------------------------------------- reads


async def read_load(
    edge: str, *, users: int, seconds: float, disrupt: list[tuple[float, list[str]]] | None = None
) -> tuple[Sampler, float, list[str]]:
    api = RefereeClient(edge, "sim-load-viewer@example.com", role="viewer")
    await api.login()
    ids = [i["id"] for i in await api.incidents()][:200]
    if not ids:
        raise SystemExit("no incidents to read; run the scenarios or the storm first")
    sampler = Sampler()
    notes: list[str] = []
    limits = httpx.Limits(max_connections=users, max_keepalive_connections=users)
    headers = {"authorization": f"Bearer {api.token}"}
    async with httpx.AsyncClient(
        base_url=edge, timeout=30.0, limits=limits, headers=headers
    ) as http:
        stop = time.perf_counter() + seconds
        rng = random.Random()  # noqa: S311 - load shape only

        async def user() -> None:
            while time.perf_counter() < stop:
                roll = rng.random()
                if roll < 0.3:
                    url = "/v1/incidents?limit=50"
                elif roll < 0.8:
                    url = f"/v1/incidents/{rng.choice(ids)}"
                else:
                    url = f"/v1/incidents/{rng.choice(ids)}/timeline"
                started = time.perf_counter()
                try:
                    resp = await http.get(url)
                    sampler.add(started, resp.status_code)
                except httpx.HTTPError:
                    sampler.add(started, None)
                await asyncio.sleep(rng.uniform(0.0, 0.2))  # think time

        async def disruptor() -> None:
            t0 = time.perf_counter()
            for offset, cmd in disrupt or []:
                await asyncio.sleep(max(0.0, t0 + offset - time.perf_counter()))
                out = await asyncio.to_thread(docker, *cmd)
                notes.append(f"+{offset:.0f}s docker {' '.join(cmd)}: {out[:60]}")

        t0 = time.perf_counter()
        await asyncio.gather(disruptor(), *(user() for _ in range(users)))
        elapsed = time.perf_counter() - t0
    return sampler, elapsed, notes


def upstreams_seen() -> dict[str, int]:
    """How many requests each API replica served, from the edge's access log."""
    seen: dict[str, int] = {}
    for line in docker("logs", "--since", "3m", "rr-sim-edge-1").splitlines():
        if " up=" in line:
            addr = line.split(" up=")[1].split()[0]
            for a in addr.split(","):
                seen[a.strip()] = seen.get(a.strip(), 0) + 1
    return seen


async def reads(edge: str, users: int, seconds: float, sender: str = "python") -> Result:
    if sender == "k6":
        s = await asyncio.to_thread(k6, "reads", USERS=users, SECONDS=int(seconds))
    else:
        sampler, elapsed, _ = await read_load(edge, users=users, seconds=seconds)
        s = {"sender": "python", **sampler.summary(elapsed)}
    replicas = {k: v for k, v in upstreams_seen().items() if k != "-"}
    passed = (
        s["error_rate"] <= THRESHOLDS["reads_error_rate"]
        and s["p95_ms"] <= THRESHOLDS["reads_p95_ms"]
        and s["p99_ms"] <= THRESHOLDS["reads_p99_ms"]
        and len(replicas) >= 2
    )
    return Result("reads", passed, {"users": users, **s, "replicas": replicas})


async def api_failover(edge: str) -> Result:
    sampler, elapsed, notes = await read_load(
        edge,
        users=20,
        seconds=40,
        disrupt=[(10, ["kill", "rr-sim-api-1"]), (25, ["start", "rr-sim-api-1"])],
    )
    s = sampler.summary(elapsed)
    return Result("api_failover", s["error_rate"] <= THRESHOLDS["failover_error_rate"], s, notes)


async def pg_restart(edge: str, cloud: str, database_url: str) -> Result:
    sampler, elapsed, notes = await read_load(
        edge, users=10, seconds=60, disrupt=[(10, ["restart", "rr-sim-postgres-1"])]
    )
    s = sampler.summary(elapsed)
    # Recovery: from the first failure to the first success after the last failure.
    tl = sampler.timeline
    fails = [t for t, ok in tl if not ok]
    recovery = 0.0
    if fails:
        after = [t for t, ok in tl if ok and t > fails[-1]]
        recovery = (after[0] - fails[0]) if after else float("inf")
    # The pipeline must work again without restarting anything: a fresh alert gets an
    # incident and a finished investigation.
    project = f"pgcheck-{uuid.uuid4().hex[:6]}"
    await register(database_url, [project])
    async with httpx.AsyncClient(base_url=edge, timeout=30.0) as http:
        resp = await http.post(
            "/internal/alerts/pubsub",
            json=push(project, f"0.{project}-1", "open", f"{project}-open"),
        )
    notes.append(f"fresh alert after restart answered HTTP {resp.status_code}")
    finished = 0
    for _ in range(60):
        finished = await scalar(
            database_url,
            "SELECT count(*) FROM investigations v JOIN incidents i ON i.id = v.incident_id "
            "JOIN services s ON s.id = i.service_id "
            "WHERE s.project = :project AND v.status = 'completed'",
            project=project,
        )
        if finished:
            break
        await asyncio.sleep(2)
    restarts = docker(
        "inspect",
        "-f",
        "{{.Name}} {{.RestartCount}}",
        "rr-sim-api-1",
        "rr-sim-api-2",
        "rr-sim-worker-1",
        "rr-sim-executor-1",
    )
    passed = recovery <= THRESHOLDS["pg_recovery_s"] and finished == 1
    return Result(
        "pg_restart",
        passed,
        {**s, "recovery_seconds": round(recovery, 1), "post_restart_investigation": finished},
        [*notes, f"container restart counts: {restarts.replace(chr(10), '; ')}"],
    )


# ---------------------------------------------------------------- main


def render(results: list[Result]) -> str:
    lines = ["# Load and chaos suite", "", f"Thresholds (fixed before the run): `{THRESHOLDS}`", ""]
    for r in results:
        lines.append(f"## {r.name}: {'pass' if r.passed else 'FAIL'}")
        lines.append("")
        lines += [f"- {k}: {v}" for k, v in r.numbers.items()]
        lines += [f"- note: {n}" for n in r.notes]
        lines.append("")
    return "\n".join(lines)


async def main_async(a: argparse.Namespace) -> bool:
    results: list[Result] = []
    for name in a.tests:
        print(f"== {name}", flush=True)
        if name == "storm":
            r = await storm(
                a.edge,
                a.database_url,
                services=a.services,
                per_service=a.per_service,
                concurrency=a.concurrency,
                sender=a.sender,
            )
        elif name == "reads":
            r = await reads(a.edge, a.users, a.seconds, sender=a.sender)
        elif name == "api_failover":
            r = await api_failover(a.edge)
        elif name == "pg_restart":
            r = await pg_restart(a.edge, a.cloud, a.database_url)
        else:
            raise SystemExit(f"unknown test {name}")
        print(json.dumps(asdict(r), indent=1, default=str), flush=True)
        results.append(r)
    md = render(results)
    stem = f"{datetime.now(UTC):%Y-%m-%d}-{a.label}"
    write_results(Path(a.out), stem, [asdict(r) for r in results], md)
    print(md)
    return all(r.passed for r in results)


def main() -> None:
    p = argparse.ArgumentParser(prog="rr_sim.load")
    p.add_argument("tests", nargs="*", default=["storm", "reads", "api_failover", "pg_restart"])
    p.add_argument("--edge", default="http://localhost:8100")
    p.add_argument("--cloud", default="http://localhost:9100")
    p.add_argument(
        "--database-url", default="postgresql+asyncpg://referee:referee@localhost:5544/referee"
    )
    p.add_argument("--services", type=int, default=40)
    p.add_argument("--per-service", type=int, default=10)
    p.add_argument("--concurrency", type=int, default=64)
    p.add_argument(
        "--sender",
        choices=["k6", "python"],
        default="k6",
        help="who generates storm and read load: k6 inside the network, or this process",
    )
    p.add_argument("--users", type=int, default=100)
    p.add_argument("--seconds", type=float, default=60)
    p.add_argument("--out", default="sim/results")
    p.add_argument("--label", default="load")
    a = p.parse_args()
    raise SystemExit(0 if asyncio.run(main_async(a)) else 1)


if __name__ == "__main__":
    main()
