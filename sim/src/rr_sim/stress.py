"""High-traffic suite: many client machines at once, against production-shaped limits.

Run locally with replay workers. Mixed seeds a fresh database for later reads.

    export SIM_MODEL=replay
    docker compose -f sim/docker-compose.yml -f sim/docker-compose.prod-shape.yml up -d --wait
    uv run python -m rr_sim.stress mixed saturate race soak --seed-race

The seeded race starts at approval. Omit --seed-race only when workers can investigate
the simulated canaries. The mixed scenario deliberately stops and restores two replicas.

Each "client machine" is its own k6 container with its own IP on the lab's `internet`
network, from which only the edge load balancer is reachable, and its own set of signed-in
identities. The mixed, saturation and soak runs sample CPU, memory, database connections
and job backlog, waiting two seconds between samples.

Pass thresholds are fixed here, before any run (``THRESHOLDS``):

- target: full constant arrival rate for --hold-s. No errors, drops, restarts or slow windows.
- saturate: reads ramp until latency or errors break. Passes if the referee sustains the
  floor rate with p95 under 800 ms and no errors, never answers 500, restarts no
  container, and recovers within 60 s after the load stops. The rate where it breaks is
  measured and reported, not graded.
- race: operators on several machines race to approve or reject the same proposals.
  Every proposal ends with exactly one decision, a traffic write happens if and only if
  that decision was approve, and every request is answered 200 or 409.
- mixed: reads and an alert storm with redelivery at once, while an API
  replica and a worker are killed. Every alert key gets exactly one incident, and reads
  stay under 1% errors with no 500s.
- soak: steady dashboard reads for a long period. No errors, no container's memory grows more
  than 25% after warm-up, and database connections stay under the limit.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import csv
import gzip
import json
import random
import statistics
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

from rr_db.engine import make_engine
from rr_sim.director.clients import CloudClient, RefereeClient, commit_sha
from rr_sim.director.run import _split, register, write_results
from rr_sim.director.scenarios import bad_commit
from rr_sim.load import K6_DIR, K6_IMAGE, Result, docker, push
from rr_sim.race_seed import LAB_CLOUD, LAB_DB, LAB_EDGE, LAB_PROJECT, seed_proposals

THRESHOLDS: dict[str, float] = {
    "saturate_floor_rps": 200.0,  # reads/s the referee must sustain at p95 < 800 ms
    "saturate_p95_ms": 800.0,
    "saturate_error_rate": 0.01,  # the knee: first 10 s window above either limit
    "saturate_recovery_s": 60.0,  # back to p95 < 800 ms after the load stops
    "race_decision_p95_ms": 2000.0,
    "mixed_read_error_rate": 0.01,  # replicas are killed during the run
    "soak_memory_growth": 0.25,  # per container, after the first 5 minutes
    "soak_error_rate": 0.0,
    "db_connection_limit": 60.0,  # max_connections in docker-compose.prod-shape.yml
}

PROJECT = LAB_PROJECT
INTERNET = f"{PROJECT}_internet"
OUT = K6_DIR / "out"


# ---------------------------------------------------------------- client machines


@dataclass
class Client:
    """One k6 container: a separate machine with its own IP and identities."""

    name: str
    script: str
    env: dict[str, str | int]
    run_id: str
    proc: subprocess.Popen[str] | None = None

    @property
    def summary_path(self) -> Path:
        return OUT / f"{self.name}-{self.run_id}.json"

    @property
    def csv_path(self) -> Path:
        return OUT / f"{self.name}-{self.run_id}.csv.gz"

    def start(self) -> None:
        OUT.mkdir(parents=True, exist_ok=True)
        env_args = [arg for k, v in self.env.items() for arg in ("-e", f"{k}={v}")]
        cmd = [
            "docker", "run", "--rm",
            "--name", f"{PROJECT}-client-{self.name}",
            "--hostname", self.name,
            "--network", INTERNET,
            "-v", f"{K6_DIR}:/k6",
            "-e", f"CLIENT={self.name}",
            *env_args,
            K6_IMAGE, "run", "--quiet",
            "--summary-export", f"/k6/out/{self.summary_path.name}",
            "--out", f"csv=/k6/out/{self.csv_path.name}",
            f"/k6/{self.script}",
        ]  # fmt: skip
        self.proc = subprocess.Popen(  # noqa: S603 - fixed docker CLI command
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )

    async def wait(self) -> dict[str, Any]:
        assert self.proc is not None
        out, _ = await asyncio.to_thread(self.proc.communicate)
        if self.proc.returncode or not self.summary_path.exists():
            raise RuntimeError(
                f"{self.name}: k6 failed (exit {self.proc.returncode})\n{out[-2000:]}"
            )
        summary: dict[str, Any] = json.loads(self.summary_path.read_text())
        if metric(summary, "iterations", "count") < 1:
            raise RuntimeError(f"{self.name}: k6 completed no iterations")
        summary["_exit"] = self.proc.returncode
        return summary


def metric(summary: dict[str, Any], name: str, key: str, default: float = 0.0) -> float:
    return float(summary.get("metrics", {}).get(name, {}).get(key, default))


@dataclass
class Window:
    start: int
    requests: int = 0
    errors: int = 0
    server_errors: int = 0  # 5xx other than 503
    unavailable: int = 0
    transport_errors: int = 0
    durations: list[float] = field(default_factory=list)

    def p95(self) -> float:
        return p95_ms(self.durations)


def p95_ms(durations: list[float]) -> float:
    """Nearest rank across every request in the supplied population."""
    if not durations:
        return 0.0
    return sorted(durations)[(95 * len(durations) - 1) // 100]


def windows(paths: list[Path], scenario: str, width: int = 10) -> list[Window]:
    """Per-request rows from every client's CSV, merged into fixed time windows."""
    by_start: dict[int, Window] = {}
    for path in paths:
        with gzip.open(path, "rt", newline="") as f:
            for row in csv.DictReader(f):
                if row.get("scenario") != scenario or row["metric_name"] != "http_req_duration":
                    continue
                t = int(float(row["timestamp"]))
                w = by_start.setdefault(t - t % width, Window(t - t % width))
                w.requests += 1
                w.durations.append(float(row["metric_value"]))
                status = int(row.get("status") or 0)
                if status != 200:
                    w.errors += 1
                if status == 503:
                    w.unavailable += 1
                if status == 0:
                    w.transport_errors += 1
                if status >= 500 and status != 503:
                    w.server_errors += 1
    return [by_start[k] for k in sorted(by_start)]


# ---------------------------------------------------------------- sampler


@dataclass
class Sample:
    at: float
    cpu: dict[str, float]
    mem_mib: dict[str, float]
    db_connections: int
    jobs_due: int


def _mib(s: str) -> float:
    n = s.strip()
    for unit, factor in (("GiB", 1024.0), ("MiB", 1.0), ("KiB", 1 / 1024), ("B", 1 / 1024**2)):
        if n.endswith(unit):
            return float(n[: -len(unit)]) * factor
    return 0.0


class ResourceSampler:
    """Every container's CPU and memory, DB connections and job backlog, every 2 s."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.samples: list[Sample] = []
        self._task: asyncio.Task[None] | None = None

    async def _loop(self) -> None:
        engine = make_engine(self.database_url, pool_size=1)
        try:
            while True:
                raw = await asyncio.to_thread(
                    docker, "stats", "--no-stream", "--format", "{{json .}}"
                )
                cpu: dict[str, float] = {}
                mem: dict[str, float] = {}
                for line in raw.splitlines():
                    with contextlib.suppress(ValueError, KeyError):
                        row = json.loads(line)
                        name = row["Name"]
                        if not name.startswith(f"{PROJECT}-") or "-client-" in name:
                            continue
                        cpu[name] = float(row["CPUPerc"].rstrip("%"))
                        mem[name] = _mib(row["MemUsage"].split("/")[0])
                conns = due = -1
                with contextlib.suppress(Exception):
                    async with engine.connect() as c:
                        conns = int(
                            (
                                await c.execute(
                                    text(
                                        "SELECT count(*) FROM pg_stat_activity "
                                        "WHERE datname = current_database()"
                                    )
                                )
                            ).scalar_one()
                        )
                        due = int(
                            (
                                await c.execute(
                                    text(
                                        "SELECT count(*) FROM jobs WHERE status = 'pending' "
                                        "AND next_run_at <= now()"
                                    )
                                )
                            ).scalar_one()
                        )
                self.samples.append(Sample(time.time(), cpu, mem, conns, due))
                await asyncio.sleep(2)
        finally:
            await engine.dispose()

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def at(self, t: float) -> Sample | None:
        near = [s for s in self.samples if abs(s.at - t) <= 6]
        return near[-1] if near else None

    def summary(self) -> dict[str, Any]:
        if not self.samples:
            return {}
        groups: dict[str, list[float]] = {}
        for s in self.samples:
            for name, v in s.cpu.items():
                groups.setdefault(service_of(name), []).append(v)
        return {
            "peak_cpu_pct_by_service": {k: round(max(v), 1) for k, v in sorted(groups.items())},
            "peak_db_connections": max(s.db_connections for s in self.samples),
            "peak_jobs_due": max(s.jobs_due for s in self.samples),
        }


def service_of(container: str) -> str:
    """rr-sim-api-2 -> api"""
    parts = container.removeprefix(f"{PROJECT}-").rsplit("-", 1)
    return parts[0] if len(parts) == 2 and parts[1].isdigit() else container


def restarts() -> dict[str, tuple[int, bool]]:
    names = docker("ps", "-a", "--filter", f"name={PROJECT}-", "--format", "{{.Names}}").split()
    out: dict[str, tuple[int, bool]] = {}
    for n in names:
        if "-client-" in n:
            continue
        raw = docker("inspect", "-f", "{{.RestartCount}} {{.State.OOMKilled}}", n).split()
        if len(raw) == 2:
            out[n] = (int(raw[0]), raw[1] == "true")
    return out


def restarted(before: dict[str, tuple[int, bool]], after: dict[str, tuple[int, bool]]) -> list[str]:
    changed = {
        n for n, (count, oom) in after.items() if oom or count > before.get(n, (0, False))[0]
    }
    return sorted(changed | (before.keys() - after.keys()))


# ---------------------------------------------------------------- saturate


async def saturate(
    database_url: str,
    clients: int,
    peak_rps: float,
    ramp_s: int,
    hold_s: int,
    run_id: str,
    *,
    steady: bool = False,
) -> Result:
    if steady and (clients < 1 or hold_s < 10 or peak_rps < clients or peak_rps % clients):
        raise ValueError("target needs >=10 seconds and an integral rate per client")
    per = max(1.0, peak_rps / clients)
    stages = json.dumps(
        [
            {"target": round(per), "duration": f"{ramp_s}s"},
            {"target": round(per), "duration": f"{hold_s}s"},
        ]
    )
    machines = [
        Client(
            f"target-{i + 1}" if steady else f"viewers-{i + 1}",
            "viewers.js",
            {"STEADY_RATE": int(per), "STEADY_DURATION": f"{hold_s}s", "VUS": 300}
            if steady
            else {"STAGES": stages, "RATE_START": 2, "MAX_VUS": 600},
            run_id,
        )
        for i in range(clients)
    ]
    sampler = ResourceSampler(database_url)
    before = restarts()
    sampler.start()
    started = time.time()
    for m in machines:
        m.start()
    summaries = await asyncio.gather(*(m.wait() for m in machines))
    load_end = time.time()

    # Recovery: a light probe until p95 is back under the bar.
    recovery = await _recover(run_id, started=load_end)
    await sampler.stop()
    after = restarts()

    wins = windows([m.csv_path for m in machines], "viewers")
    knee = next(
        (
            w
            for w in wins
            if w.requests
            and (
                w.p95() > THRESHOLDS["saturate_p95_ms"]
                or w.errors / w.requests > THRESHOLDS["saturate_error_rate"]
            )
        ),
        None,
    )
    healthy = [
        w
        for w in wins
        if (knee is None or w.start < knee.start)
        and w.errors == 0
        and w.p95() < THRESHOLDS["saturate_p95_ms"]
    ]
    best = max((w.requests / 10 for w in healthy), default=0.0)
    dropped = sum(metric(s, "dropped_iterations", "count") for s in summaries)
    server_errors = sum(w.server_errors for w in wins)
    at_knee = sampler.at(knee.start) if knee else None
    numbers: dict[str, Any] = {
        "clients": clients,
        "requested_peak_rps": peak_rps,
        "best_healthy_rps": round(best, 1),
        "knee_rps": round(knee.requests / 10, 1) if knee else None,
        "knee_p95_ms": round(knee.p95(), 1) if knee else None,
        "knee_error_rate": round(knee.errors / knee.requests, 4) if knee else None,
        "requests": sum(w.requests for w in wins),
        "successful_requests": sum(w.requests - w.errors for w in wins),
        "http_503": sum(w.unavailable for w in wins),
        "transport_errors": sum(w.transport_errors for w in wins),
        "errors": sum(w.errors for w in wins),
        "server_errors_non_503": server_errors,
        "dropped_iterations": int(dropped),
        "recovery_s": recovery,
        "restarted_containers": restarted(before, after),
        "curve": [
            {
                "t": max(0, w.start - int(started)),
                "rps": w.requests / 10,
                "successful_rps": (w.requests - w.errors) / 10,
                "p95_ms": round(w.p95(), 1),
                "error_rate": round(w.errors / w.requests, 4) if w.requests else 0,
            }
            for w in wins
        ],
        **sampler.summary(),
    }
    if at_knee:
        top = sorted(at_knee.cpu.items(), key=lambda kv: -kv[1])[:4]
        numbers["at_knee"] = {
            "busiest_containers_cpu_pct": dict(top),
            "db_connections": at_knee.db_connections,
            "jobs_due": at_knee.jobs_due,
        }
    passed = (
        best >= THRESHOLDS["saturate_floor_rps"]
        and numbers["requests"] == sum(metric(s, "iterations", "count") for s in summaries)
        and server_errors == 0
        and not numbers["restarted_containers"]
        and recovery is not None
        and recovery <= THRESHOLDS["saturate_recovery_s"]
        and 0 < numbers.get("peak_db_connections", 0) <= THRESHOLDS["db_connection_limit"]
    )
    notes = [
        f"{clients} machines targeted {peak_rps:.0f} reads/s after a {ramp_s}s ramp "
        f"and held that target for {hold_s}s.",
        "The verdict grades the floor and recovery. Check successful reads and drops for capacity.",
    ]
    if steady:
        durations = [d for w in wins for d in w.durations]
        expected = int(per) * hold_s
        counts = [int(metric(s, "iterations", "count")) for s in summaries]
        numbers.update(
            duration_s=hold_s,
            expected_per_client=expected,
            iterations_per_client=counts,
            mean_successful_rps=round(numbers["successful_requests"] / hold_s, 3),
            p95_ms=round(p95_ms(durations), 2),
            worst_window_p95_ms=round(max((w.p95() for w in wins), default=0), 2),
            max_ms=round(max(durations, default=0), 2),
            reads_over_budget=sum(d >= THRESHOLDS["saturate_p95_ms"] for d in durations),
        )
        passed = (
            passed
            and not numbers["errors"]
            and not dropped
            and all(n >= expected for n in counts)
            and all(w.p95() < THRESHOLDS["saturate_p95_ms"] for w in wins)
        )
        return Result(
            "target",
            passed,
            numbers,
            [
                "Constant rate. Require every client's full count, zero drops and errors, "
                "and p95 below 800 ms in every window, including partial windows."
            ],
        )
    return Result("saturate", passed, numbers, notes)


async def _recover(run_id: str, started: float) -> float | None:
    """Seconds after the load stopped until a light read load is back under the bar."""
    deadline = started + 180
    while time.time() < deadline:
        probe = Client(
            f"recovery-{uuid.uuid4().hex[:4]}",
            "viewers.js",
            {
                "STAGES": json.dumps([{"target": 5, "duration": "5s"}]),
                "RATE_START": 5,
                "IDENTITIES": 1,
            },
            run_id,
        )
        probe.start()
        # A failed login during recovery is a failed probe. Keep the ramp results.
        try:
            s = await probe.wait()
        except RuntimeError:
            await asyncio.sleep(2)
            continue
        if (
            metric(s, "http_req_failed", "value", 1.0) == 0
            and metric(s, "http_req_duration", "p(95)", 1e9) < THRESHOLDS["saturate_p95_ms"]
        ):
            return round(time.time() - started, 1)
        await asyncio.sleep(2)
    return None


# ---------------------------------------------------------------- race


async def proposals(
    api_url: str, cloud_url: str, database_url: str, count: int, run_id: str, timeout_s: float = 900
) -> list[str]:
    """Deploy a bad canary on `count` fresh services and wait for their proposals."""
    cloud = CloudClient(cloud_url)
    projects = [f"sim-race-{run_id}-{i:02d}" for i in range(count)]
    for p in projects:
        await cloud.create_service(
            p,
            rps=3.0,
            backfill_minutes=40,
            baseline={"commit": commit_sha(), "message": "release 2026.12.1", "author": "ci-bot"},
        )
    await register(database_url, projects)
    await asyncio.sleep(150)  # warm-up, as the director does
    for p in projects:
        await cloud.deploy(p, **bad_commit())
    sql = text(
        "SELECT i.id::text, i.state FROM incidents i JOIN services s ON s.id = i.service_id "
        "WHERE s.project LIKE :p"
    )
    engine = make_engine(database_url, pool_size=1)
    rows: list[tuple[str, str]] = []
    try:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            async with engine.connect() as c:
                rows = [(r[0], r[1]) for r in await c.execute(sql, {"p": f"sim-race-{run_id}-%"})]
            if len(rows) >= count and all(st not in ("OPEN", "INVESTIGATING") for _, st in rows):
                break
            await asyncio.sleep(10)
    finally:
        await engine.dispose()
    await cloud.http.aclose()
    _ = api_url  # proposals are read back through the API by the race itself
    return [iid for iid, st in rows if st == "AWAITING_APPROVAL"]


async def race(
    api_url: str, cloud_url: str, database_url: str, incident_ids: list[str],
    clients: int, rate: int, seconds: int, run_id: str,
) -> Result:  # fmt: skip
    if not incident_ids:
        return Result("race", False, {}, ["no proposals reached AWAITING_APPROVAL"])
    api = RefereeClient(api_url, "sim-race-auditor@example.com", role="viewer")
    await api.login()
    actions = []
    for iid in incident_ids:
        detail = await api.detail(iid)
        a = detail.get("action") or {}
        if (
            not detail["service"]["project"].startswith(f"sim-race-{run_id}-")
            or a.get("state") != "PROPOSED"
        ):
            await api.http.aclose()
            return Result(
                "race", False, {}, ["unexpected proposal outside this race or no longer open"]
            )
        actions.append({"id": a["id"], "hash": a["proposal_hash"], "version": a["version"]})
    machines = [
        Client(
            f"operators-{i + 1}",
            "operators.js",
            {
                "RATE": rate,
                "SECONDS": seconds,
                "IDENTITIES": 10,
                "REJECT_SHARE": "0.1",
                "ACTIONS": json.dumps(actions),
            },
            run_id,
        )
        for i in range(clients)
    ]
    for m in machines:
        m.start()
    summaries = await asyncio.gather(*(m.wait() for m in machines))
    await asyncio.sleep(90)  # let the executor apply approved rollbacks

    cloud = CloudClient(cloud_url)
    engine = make_engine(database_url, pool_size=1)
    wrong: list[str] = []
    approved = rejected = 0
    try:
        for iid in incident_ids:
            d = await api.detail(iid)
            action = d.get("action") or {}
            async with engine.connect() as c:
                n = int(
                    (
                        await c.execute(
                            text("SELECT count(*) FROM decisions WHERE action_id = :a"),
                            {"a": action.get("id")},
                        )
                    ).scalar_one()
                )
            decision = (action.get("decision") or {}).get("decision")
            state = await cloud.state(d["service"]["project"])
            writes = int(state.get("updates", -1))
            live = _split(state["service"]["traffic"])
            approved += decision == "approve"
            rejected += decision == "reject"
            if n != 1:
                wrong.append(f"{iid[:8]}: {n} decisions")
            elif decision == "approve":
                if (
                    writes != 1
                    or action["state"] != "APPLIED"
                    or live != _split(action["after_traffic"])
                ):
                    wrong.append(f"{iid[:8]}: approval mismatch ({writes} writes, {live})")
            elif decision == "reject":
                if (
                    writes != 0
                    or action["state"] != "REJECTED"
                    or live != _split(action["before_traffic"])
                ):
                    wrong.append(f"{iid[:8]}: rejection mismatch ({writes} writes, {live})")
            else:
                wrong.append(f"{iid[:8]}: decision missing from API")
    finally:
        await engine.dispose()
        await api.http.aclose()
        await cloud.http.aclose()

    other = sum(metric(s, "decision_other", "count") for s in summaries)
    p95 = max(metric(s, "decision_duration", "p(95)", 1e9) for s in summaries)
    numbers: dict[str, Any] = {
        "proposals": len(incident_ids),
        "client_machines": clients,
        "operators": clients * 10,
        "requests": int(sum(metric(s, "iterations", "count") for s in summaries)),
        "dropped_iterations": int(sum(metric(s, "dropped_iterations", "count") for s in summaries)),
        "answered_200": int(sum(metric(s, "decision_200", "count") for s in summaries)),
        "answered_409": int(sum(metric(s, "decision_409", "count") for s in summaries)),
        "answered_other": int(other),
        "decision_p95_ms": round(p95, 1),
        "approved": approved,
        "rejected": rejected,
        "violations": wrong,
    }
    passed = (
        not wrong
        and other == 0
        and p95 <= THRESHOLDS["race_decision_p95_ms"]
        and numbers["requests"] == numbers["answered_200"] + numbers["answered_409"]
        and numbers["answered_200"] >= len(incident_ids)
        and numbers["dropped_iterations"] == 0
    )
    return Result(
        "race", passed, numbers, ["Decision p95 is the slowest client's p95, excluding login."]
    )


# ---------------------------------------------------------------- mixed and soak


def storm_messages(run_id: str, services: int, per_service: int) -> Path:
    """Three deliveries per open, shuffled with closes for about 15% of keys."""
    rng = random.Random(run_id)  # noqa: S311 - load shape, not security
    msgs: list[dict[str, Any]] = []
    for s in range(services):
        project = f"sim-mix-{run_id}-{s:02d}"
        for k in range(per_service):
            key = f"0.{project}-{k}"
            mid = f"{run_id}-{s}-{k}"
            if rng.random() < 0.15:
                msgs.append(push(project, key, "closed", f"{mid}-close"))
            msgs += [push(project, key, "open", f"{mid}-open")] * 3
    rng.shuffle(msgs)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"messages-{run_id}.json"
    path.write_text(json.dumps(msgs))
    return path


async def replica_failover(log: list[str]) -> None:
    """Restore only the replicas we stopped, including on cancellation."""
    stopped: list[str] = []
    try:
        await asyncio.sleep(40)
        for name in (f"{PROJECT}-api-1", f"{PROJECT}-worker-2"):
            result = docker("kill", name)
            if result != name:
                raise RuntimeError(f"could not stop {name}: {result}")
            stopped.append(name)
            log.append(f"kill {name}")
            await asyncio.sleep(20)
    finally:
        failed = []
        for name in stopped:
            if docker("start", name) == name:
                log.append(f"start {name}")
            else:
                failed.append(name)
        if failed:
            raise RuntimeError(f"could not restore {failed}")


async def mixed(
    database_url: str, read_rps: float, run_id: str, services: int = 40, per_service: int = 25
) -> Result:
    projects = [f"sim-mix-{run_id}-{s:02d}" for s in range(services)]
    await register(database_url, projects)
    msgs = storm_messages(run_id, services, per_service)
    stages = json.dumps(
        [
            {"target": round(read_rps / 3), "duration": "20s"},
            {"target": round(read_rps / 3), "duration": "160s"},
        ]
    )
    machines = [
        Client(f"mixed-viewers-{i + 1}", "viewers.js", {"STAGES": stages, "RATE_START": 5}, run_id)
        for i in range(3)
    ] + [
        Client(
            "mixed-pubsub",
            "storm.js",
            {"MESSAGES": f"/k6/out/{msgs.name}", "CONCURRENCY": 64},
            run_id,
        )
    ]
    sampler = ResourceSampler(database_url)
    sampler.start()
    machines[-1].start()  # Pub/Sub first: on a fresh database there is nothing to read yet
    await asyncio.sleep(15)
    for m in machines[:-1]:
        m.start()
    chaos_log: list[str] = []

    chaos_task = asyncio.create_task(replica_failover(chaos_log))
    try:
        summaries = await asyncio.gather(*(m.wait() for m in machines))
        await chaos_task
    finally:
        chaos_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await chaos_task
        await sampler.stop()

    keys = services * per_service
    engine = make_engine(database_url, pool_size=1)
    try:
        async with engine.connect() as c:
            like = f"0.sim-mix-{run_id}-%"
            incidents = int(
                (
                    await c.execute(
                        text("SELECT count(*) FROM incidents WHERE provider_incident_key LIKE :k"),
                        {"k": like},
                    )
                ).scalar_one()
            )
            dup_keys = int(
                (
                    await c.execute(
                        text(
                            "SELECT count(*) FROM (SELECT provider_incident_key FROM incidents "
                            "WHERE provider_incident_key LIKE :k GROUP BY 1 HAVING count(*) > 1) d"
                        ),
                        {"k": like},
                    )
                ).scalar_one()
            )
    finally:
        await engine.dispose()

    reads = windows([m.csv_path for m in machines[:3]], "viewers")
    read_req = sum(w.requests for w in reads)
    read_err = sum(w.errors for w in reads)
    read_500 = sum(w.server_errors for w in reads)
    pubsub = summaries[-1]
    numbers = {
        "alert_keys": keys,
        "incidents": incidents,
        "duplicate_incident_keys": dup_keys,
        "pushes": int(metric(pubsub, "http_reqs", "count")),
        "push_failed_rate": round(metric(pubsub, "http_req_failed", "value"), 4),
        "push_p95_ms": round(metric(pubsub, "http_req_duration", "p(95)"), 1),
        "reads": read_req,
        "read_error_rate": round(read_err / read_req, 4) if read_req else None,
        "read_server_errors_non_503": read_500,
        "read_p95_ms": round(p95_ms([d for w in reads for d in w.durations]), 1),
        "chaos": chaos_log,
        **sampler.summary(),
    }
    passed = (
        incidents == keys
        and dup_keys == 0
        and metric(pubsub, "http_req_failed", "value", 1) == 0
        and numbers["pushes"] == len(json.loads(msgs.read_text()))
        and read_req == sum(metric(s, "iterations", "count") for s in summaries[:3])
        and read_req > 0
        and read_err / read_req <= THRESHOLDS["mixed_read_error_rate"]
        and read_500 == 0
        and 0 < numbers.get("peak_db_connections", 0) <= THRESHOLDS["db_connection_limit"]
    )
    return Result("mixed", passed, numbers, [])


async def soak(database_url: str, minutes: float, read_rps: float, run_id: str) -> Result:
    seconds = int(minutes * 60)
    stages = json.dumps([{"target": round(read_rps / 2), "duration": f"{seconds}s"}])
    machines = [
        Client(
            f"soak-viewers-{i + 1}",
            "viewers.js",
            # Reserve the existing VU ceiling up front. Growing the pool on demand
            # dropped scheduled arrivals during short stalls in the 150/s soak.
            {"STAGES": stages, "RATE_START": round(read_rps / 2), "VUS": 600},
            run_id,
        )
        for i in range(2)
    ]
    sampler = ResourceSampler(database_url)
    before = restarts()
    sampler.start()
    for m in machines:
        m.start()
    summaries = await asyncio.gather(*(m.wait() for m in machines))
    await sampler.stop()
    after = restarts()

    wins = windows([m.csv_path for m in machines], "viewers")
    req = sum(w.requests for w in wins)
    err = sum(w.errors for w in wins)
    dropped = int(sum(metric(s, "dropped_iterations", "count") for s in summaries))
    warm = sampler.samples[0].at + 300 if sampler.samples else 0
    growth: dict[str, float] = {}
    expected = {n for n in before if service_of(n) != "migrate"}
    for name in sorted(expected):
        series = [s.mem_mib[name] for s in sampler.samples if s.at >= warm and name in s.mem_mib]
        if len(series) >= 10 and series[0] > 0:
            growth[name] = series[-1] / series[0] - 1
    worst = max(growth.values(), default=0.0)
    numbers = {
        "minutes": minutes,
        "target_read_rps": read_rps,
        "clients": len(machines),
        "errors": err,
        "p95_ms": round(p95_ms([d for w in wins for d in w.durations]), 1),
        "dropped_iterations": dropped,
        "missing_memory_samples": sorted(expected - growth.keys()),
        "requests": req,
        "error_rate": round(err / req, 7) if req else None,
        "p95_ms_median_window": round(statistics.median([w.p95() for w in wins]), 1)
        if wins
        else None,
        "p95_ms_worst_window": round(max((w.p95() for w in wins), default=0), 1),
        "memory_growth_after_warmup": {
            k: round(v, 4) for k, v in sorted(growth.items(), key=lambda kv: -kv[1])
        },
        "restarted_containers": restarted(before, after),
        **sampler.summary(),
    }
    passed = (
        req > 0
        and req == sum(metric(s, "iterations", "count") for s in summaries)
        and dropped == 0
        and bool(growth)
        and growth.keys() == expected
        and err / req <= THRESHOLDS["soak_error_rate"]
        and worst <= THRESHOLDS["soak_memory_growth"]
        and not numbers["restarted_containers"]
        and 0 < numbers.get("peak_db_connections", 0) <= THRESHOLDS["db_connection_limit"]
    )
    return Result("soak", passed, numbers, [])


# ---------------------------------------------------------------- report and CLI


def render(results: list[Result], started: datetime, label: str) -> str:
    lines = [
        f"# High-traffic suite: {label}",
        "",
        f"{started:%Y-%m-%dT%H:%M:%SZ} to {datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}.",
        f"Passed: **{sum(r.passed for r in results)}/{len(results)}**.",
        "",
        f"Thresholds (fixed before the run): `{THRESHOLDS}`",
        "",
    ]
    for r in results:
        lines += [f"## {r.name}: {'pass' if r.passed else 'FAIL'}", ""]
        lines += [f"- {n}" for n in r.notes]
        for k, v in r.numbers.items():
            if k == "curve":
                continue
            lines.append(f"- {k}: `{json.dumps(v) if isinstance(v, dict | list) else v}`")
        curve = r.numbers.get("curve")
        if curve:
            lines += [
                "",
                "| t (s) | reads/s | successful reads/s | p95 ms | error rate |",
                "|---|---|---|---|---|",
            ]
            lines += [
                f"| {c['t']} | {c['rps']:.0f} | {c['successful_rps']:.0f} "
                f"| {c['p95_ms']} | {c['error_rate']} |"
                for c in curve
            ]
        lines.append("")
    return "\n".join(lines)


async def main_async(a: argparse.Namespace) -> bool:
    started = datetime.now(UTC)
    run_id = uuid.uuid4().hex[:6]
    results: list[Result] = []
    for test in a.tests:
        print(f"== {test}", flush=True)
        if test in ("saturate", "target"):
            r = await saturate(
                a.database_url,
                a.clients,
                a.peak_rps,
                a.ramp_s,
                a.hold_s,
                run_id,
                steady=test == "target",
            )
        elif test == "race":
            if a.seed_race:
                if (a.edge, a.cloud, a.database_url) != (LAB_EDGE, LAB_CLOUD, LAB_DB):
                    raise SystemExit("--seed-race only supports the default local lab")
                ids = await seed_proposals(a.proposals, run_id)
            else:
                ids = await proposals(a.edge, a.cloud, a.database_url, a.proposals, run_id)
            print(f"{len(ids)} proposals awaiting approval", flush=True)
            r = await race(
                a.edge, a.cloud, a.database_url, ids, a.clients, a.race_rate, a.race_s, run_id
            )
            if a.seed_race:
                r.notes.append("Synthetic proposals. Investigation and policy were not exercised.")
            if len(ids) != a.proposals:
                r.passed = False
                r.notes.append(
                    f"Only {len(ids)} of {a.proposals} expected proposals were available"
                )
        elif test == "mixed":
            r = await mixed(a.database_url, a.read_rps, run_id)
        elif test == "soak":
            r = await soak(a.database_url, a.soak_minutes, a.read_rps, run_id)
        else:
            raise SystemExit(f"unknown test {test}")
        shown = {k: v for k, v in r.numbers.items() if k != "curve"}
        print(f"{r.name}: {'pass' if r.passed else 'FAIL'} {json.dumps(shown)}", flush=True)
        results.append(r)
        # Preserve completed scenarios if a later test is interrupted.
        md = render(results, started, a.label)
        payload = {
            "label": a.label,
            "run_id": run_id,
            "thresholds": THRESHOLDS,
            "results": [r.__dict__ for r in results],
        }
        stem = f"{started:%Y-%m-%d}-{a.label}"
        write_results(Path(a.out), stem, payload, md)
    print(md)
    return all(r.passed for r in results)


def main() -> None:
    p = argparse.ArgumentParser(prog="rr_sim.stress")
    p.add_argument("tests", nargs="*", default=["saturate", "race", "mixed", "soak"])
    p.add_argument("--edge", default=LAB_EDGE)
    p.add_argument("--cloud", default=LAB_CLOUD)
    p.add_argument("--database-url", default=LAB_DB)
    p.add_argument("--clients", type=int, default=4, help="client machines per test")
    p.add_argument("--peak-rps", type=float, default=1200)
    p.add_argument("--ramp-s", type=int, default=240)
    p.add_argument("--hold-s", type=int, default=60)
    p.add_argument(
        "--seed-race", action="store_true", help="seed local proposals for replay workers"
    )
    p.add_argument("--proposals", type=int, default=12)
    p.add_argument("--race-rate", type=int, default=40, help="decisions/s per client machine")
    p.add_argument("--race-s", type=int, default=30)
    p.add_argument("--read-rps", type=float, default=150)
    p.add_argument("--soak-minutes", type=float, default=30)
    p.add_argument("--out", default="sim/results")
    p.add_argument("--label", default="stress")
    raise SystemExit(0 if asyncio.run(main_async(p.parse_args())) else 1)


if __name__ == "__main__":
    main()
