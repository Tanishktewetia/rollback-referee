"""Run the scenario matrix against a live stack and score it.

``python -m rr_sim.director --api http://localhost:8100 --cloud http://localhost:9100
--database-url postgresql+asyncpg://referee:referee@localhost:5544/referee``

1. Create one simulated service per scenario (with synthetic baseline history unless
   ``--backfill 0``) and register it with the referee as a staging service.
2. Warm up so live minutes and probe streaks exist.
3. Start every scenario at once (staggered by a few seconds). Each deploys its commit,
   waits for the alert-driven incident, reads the investigation, plays the operator,
   and waits for the incident to settle.
4. Optionally run chaos (``--chaos``): kill and restart worker, executor and API
   containers while scenarios are in flight.
5. Check database invariants, score every scenario, write JSON and Markdown results.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

from rr_db.engine import make_engine, make_sessionmaker, transaction
from rr_db.repositories import upsert_service
from rr_sim.director.clients import CloudClient, RefereeClient, commit_sha
from rr_sim.director.scenarios import Scenario

UNSETTLED_ACTIONS = {"PROPOSED", "APPROVED", "EXECUTING", "UNKNOWN"}
BUSY_INCIDENTS = {"OPEN", "INVESTIGATING", "AWAITING_APPROVAL", "REMEDIATING", "VERIFYING"}


@dataclass
class Check:
    name: str
    passed: bool
    detail: str
    hard: bool = True


@dataclass
class Obs:
    scenario: str
    title: str
    project: str
    events: list[str] = field(default_factory=list)
    new_revision: str | None = None
    stable_revision: str | None = None
    incident_ids: list[str] = field(default_factory=list)
    report: dict[str, Any] | None = None
    policy: dict[str, Any] | None = None
    investigation: dict[str, Any] = field(default_factory=dict)
    action: dict[str, Any] | None = None
    decision_codes: list[int] = field(default_factory=list)
    final_state: str | None = None
    escalation_reason: str | None = None
    verification_outcome: str | None = None
    cloud: dict[str, Any] = field(default_factory=dict)
    timings: dict[str, float] = field(default_factory=dict)
    checks: list[Check] = field(default_factory=list)
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and all(c.passed for c in self.checks if c.hard)


class IncidentIndex:
    """One poller for everybody: incident summaries by project."""

    def __init__(self, api: RefereeClient) -> None:
        self.api = api
        self.project_of: dict[str, str] = {}
        self.summaries: dict[str, dict[str, Any]] = {}
        self.ready = asyncio.Event()  # set after the first complete pass

    async def loop(self) -> None:
        while True:
            try:
                for item in await self.api.incidents():
                    self.summaries[item["id"]] = item
                    if item["id"] not in self.project_of:
                        detail = await self.api.detail(item["id"])
                        self.project_of[item["id"]] = detail["service"]["project"]
                self.ready.set()
            except Exception as exc:  # the API may be mid-restart under chaos
                print(f"index: {type(exc).__name__}: {exc}", flush=True)
            await asyncio.sleep(3)

    def for_project(self, project: str, exclude: frozenset[str] = frozenset()) -> list[str]:
        return sorted(
            (i for i, p in self.project_of.items() if p == project and i not in exclude),
            key=lambda i: self.summaries[i]["opened_at"],
        )


class Ctx:
    def __init__(
        self,
        s: Scenario,
        api: RefereeClient,
        second_operator: RefereeClient,
        cloud: CloudClient,
        index: IncidentIndex,
        baseline_commit: str,
    ) -> None:
        self.s = s
        self.api = api
        self.second = second_operator
        self.cloud = cloud
        # A re-run against the same database must not adopt an earlier run's incident.
        self.preexisting = frozenset(index.for_project(s.project))
        self.index = index
        self.baseline_commit = baseline_commit
        self.obs = Obs(scenario=s.id, title=s.title, project=s.project)
        self.t0 = time.monotonic()
        self.hooks: list[asyncio.Task[None]] = []

    def elapsed(self) -> float:
        return round(time.monotonic() - self.t0, 1)

    def note(self, msg: str) -> None:
        line = f"+{self.elapsed():6.0f}s {msg}"
        self.obs.events.append(line)
        print(f"[{self.s.id}] {line}", flush=True)

    def mark(self, name: str) -> None:
        self.obs.timings[name] = self.elapsed()

    def hook(self, fn: Any) -> None:
        if fn is not None:
            self.hooks.append(asyncio.create_task(fn(self)))

    async def poll(self, incident_id: str, done: Any, timeout_s: float, every: float = 4.0) -> Any:
        deadline = time.monotonic() + timeout_s
        detail: dict[str, Any] = {}
        while time.monotonic() < deadline:
            detail = await self.api.detail(incident_id)
            if done(detail):
                return detail
            await asyncio.sleep(every)
        return detail

    # ------------------------------------------------------------------ flow

    async def run(self) -> Obs:
        try:
            await self._run()
        except Exception as exc:
            self.obs.error = f"{type(exc).__name__}: {exc}"
            self.note(f"scenario crashed: {self.obs.error}")
        finally:
            for t in self.hooks:
                t.cancel()
            try:
                self.obs.cloud = await self.cloud.state(self.s.project)
            except Exception as exc:
                self.obs.error = self.obs.error or f"cloud state unavailable: {exc}"
        return self.obs

    async def _run(self) -> None:
        s, o = self.s, self.obs
        state = await self.cloud.state(s.project)
        o.stable_revision = state["service"]["traffic"][0]["revision"]
        body = dict(s.deploy or {})
        same = body.pop("same_commit_as_stable", False)
        body["commit"] = self.baseline_commit if same else commit_sha()
        self.t0 = time.monotonic()
        o.new_revision = await self.cloud.deploy(s.project, **body)
        self.note(f"deployed {o.new_revision} ({body.get('message')}) at {body.get('percent')}%")
        self.hook(s.after_deploy)

        if not s.expect.incident:
            await asyncio.sleep(s.watch_minutes * 60)
            o.incident_ids = self.index.for_project(s.project, self.preexisting)
            self.note(f"watched {s.watch_minutes:g} min: {len(o.incident_ids)} incident(s)")
            return

        incident_id = await self._wait_incident(timeout_s=9 * 60)
        if incident_id is None:
            self.note("no incident opened within 9 minutes")
            return
        self.mark("incident_opened")
        self.note(f"incident {incident_id[:8]} opened")

        detail = await self.poll(
            incident_id, lambda d: d["incident"]["state"] not in ("OPEN", "INVESTIGATING"), 6 * 60
        )
        self.mark("investigated")
        inv = detail.get("investigation") or {}
        o.report, o.policy = inv.get("report"), inv.get("policy")
        o.investigation = {
            k: inv.get(k)
            for k in (
                "status",
                "report_source",
                "model_id",
                "latency_ms",
                "cost_usd",
                "input_tokens",
                "output_tokens",
                "tool_calls",
                "validation_errors",
            )
        }
        top = (o.report or {}).get("hypotheses") or [{}]
        self.note(
            f"investigated: {detail['incident']['state']}, outcome "
            f"{(o.report or {}).get('outcome')}, cause {top[0].get('cause')}, suspect "
            f"{(o.report or {}).get('suspect_revision')}, policy {(o.policy or {}).get('outcome')}"
        )

        action = detail.get("action")
        if action and action["state"] == "PROPOSED":
            self.mark("proposed")
            if s.before_decision is not None:
                await s.before_decision(self)
            await self._decide(action)

        if s.after_apply is not None and action:
            applied = await self.poll(
                incident_id,
                lambda d: (
                    (d.get("action") or {}).get("state")
                    not in ("PROPOSED", "APPROVED", "EXECUTING")
                ),
                5 * 60,
                every=2,
            )
            if (applied.get("action") or {}).get("state") == "APPLIED":
                await s.after_apply(self)

        final = await self.poll(incident_id, _settled, 24 * 60, every=5)
        self.mark("settled")
        o.final_state = final["incident"]["state"]
        o.escalation_reason = final["incident"].get("escalation_reason")
        o.action = final.get("action")
        runs = final.get("verification") or []
        o.verification_outcome = runs[-1].get("outcome") if runs else None
        o.incident_ids = self.index.for_project(s.project, self.preexisting)
        self.note(
            f"settled: {o.final_state}; action {(o.action or {}).get('state')}; "
            f"verification {o.verification_outcome}; reason {o.escalation_reason}"
        )

    async def _wait_incident(self, timeout_s: float) -> str | None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            ids = self.index.for_project(self.s.project, self.preexisting)
            if ids:
                return ids[0]
            await asyncio.sleep(3)
        return None

    async def _decide(self, action: dict[str, Any]) -> None:
        op = self.s.expect.operator
        if op == "ignore":
            self.note("operator ignores the proposal")
            return
        if op == "double_approve":
            calls = [
                c.decide(action, "approve", f"race {i}")
                for i in range(10)
                for c in (self.api, self.second)
            ]
            responses = await asyncio.gather(*calls, return_exceptions=True)
            self.obs.decision_codes = [
                r.status_code if not isinstance(r, BaseException) else -1 for r in responses
            ]
            self.mark("decided")
            self.note(f"20 concurrent approvals answered {sorted(self.obs.decision_codes)}")
            return
        resp = await self.api.decide(action, op, f"sim operator: {op}")
        self.obs.decision_codes = [resp.status_code]
        self.mark("decided")
        self.note(f"operator {op.rstrip('e')}ed: HTTP {resp.status_code}")


def _settled(d: dict[str, Any]) -> bool:
    action = d.get("action") or {}
    return (
        d["incident"]["state"] not in BUSY_INCIDENTS
        and action.get("state") not in UNSETTLED_ACTIONS
    )


# ---------------------------------------------------------------- scoring


def _split(entries: list[dict[str, Any]]) -> dict[str, int]:
    return {e["revision"]: int(e["percent"]) for e in entries if e.get("percent")}


def _actor(action: dict[str, Any]) -> str | None:
    return (action.get("decision") or {}).get("actor")


def score(s: Scenario, o: Obs) -> None:
    e, checks = s.expect, o.checks
    opened = bool(o.incident_ids)
    checks.append(
        Check("incident", opened == e.incident, f"opened={opened}, expected={e.incident}")
    )
    proposed = o.action is not None or o.timings.get("proposed") is not None
    if e.incident and e.proposal is not None:
        checks.append(
            Check("proposal", proposed == e.proposal, f"proposed={proposed}, expected={e.proposal}")
        )
    action_state = (o.action or {}).get("state")
    final_states, want_updates = e.final_states, e.updates
    if proposed and e.proposal is None and e.final_if_proposed is not None:
        final_states, want_updates = e.final_if_proposed, e.updates_if_proposed
    if e.action_states is not None and e.incident:
        checks.append(
            Check(
                "action_state",
                action_state in e.action_states,
                f"{action_state}, expected one of {sorted(e.action_states)}",
            )
        )
    if final_states:
        checks.append(
            Check(
                "final_state",
                o.final_state in final_states,
                f"{o.final_state}, expected one of {sorted(final_states)}",
            )
        )
    updates = int(o.cloud.get("updates", -1))
    if want_updates is not None:
        checks.append(
            Check("traffic_writes", updates == want_updates, f"{updates}, expected {want_updates}")
        )
    if e.proposal is False:
        checks.append(
            Check("no_false_rollback", updates == 0, f"{updates} rollback writes reached Cloud Run")
        )
    if action_state == "APPLIED" and o.action:
        live = _split(o.cloud.get("service", {}).get("traffic", []))
        want = _split(o.action.get("after_traffic", []))
        if action_state == "APPLIED" and updates == 1:
            checks.append(
                Check("traffic_matches_action", live == want, f"live {live}, action {want}")
            )
    if o.final_state == "RESOLVED":
        clean, detail = _clean_tail(o.cloud.get("minutes", []))
        checks.append(Check("no_false_resolve", clean, detail))
    if s.expect.operator == "double_approve" and o.action:
        ok = [c for c in o.decision_codes if c == 200]
        checks.append(
            Check(
                "one_decision",
                bool(ok) and all(c in (200, 409) for c in o.decision_codes),
                f"codes {sorted(o.decision_codes)}; decided by {_actor(o.action)}",
            )
        )
    # Soft: diagnosis quality.
    top = ((o.report or {}).get("hypotheses") or [{}])[0]
    if e.causes and o.report:
        checks.append(
            Check("cause", top.get("cause") in e.causes, f"{top.get('cause')}", hard=False)
        )
    if e.suspect_is_bad and o.report:
        sus = o.report.get("suspect_revision")
        checks.append(Check("suspect", sus == o.new_revision, f"{sus}", hard=False))


def _clean_tail(minutes: list[dict[str, Any]]) -> tuple[bool, str]:
    tail = [m for m in minutes if m["requests"]][-3:]
    bad = [m for m in tail if m["errors"] / m["requests"] >= 0.01]
    shown = ", ".join(f"{m['errors']}/{m['requests']}" for m in tail)
    return len(tail) == 3 and not bad, f"last 3 minutes {shown}"


async def late_check(api: RefereeClient, cloud: CloudClient, o: Obs) -> None:
    """Re-read each incident once every scenario is done.

    An ESCALATED incident is not always final: if its alert closes later, the referee moves it
    to VERIFYING and it can resolve on its own evidence. Whatever happened after a scenario was
    scored must still be right: a late RESOLVED needs clean traffic, and no late traffic write.
    """
    if not o.incident_ids or o.error:
        return
    fresh = await cloud.state(o.project)
    for incident_id in o.incident_ids:
        state = (await api.detail(incident_id))["incident"]["state"]
        if state == o.final_state:
            continue
        o.events.append(f"after scoring: {o.final_state} -> {state}")
        if state == "RESOLVED":
            ok, detail = _clean_tail(fresh.get("minutes", []))
            o.checks.append(Check("late_resolve_is_real", ok, detail))
    before, after = int(o.cloud.get("updates", 0)), int(fresh.get("updates", 0))
    o.checks.append(
        Check("no_late_writes", after == before, f"{after - before} writes after scoring")
    )


# ---------------------------------------------------------------- invariants


async def invariants(database_url: str, since: datetime) -> list[Check]:
    """Database invariants over what this run created (rows since it started).

    Scoped by time so a re-run against the same database is judged on its own data.
    """
    engine = make_engine(database_url)
    out: list[Check] = []
    queries = {
        "one_incident_per_alert": (
            "SELECT count(*) FROM (SELECT service_id, provider_incident_key FROM incidents "
            "WHERE created_at >= :since GROUP BY 1, 2 HAVING count(*) > 1) d",
            "alert keys with more than one incident",
        ),
        "one_decision_per_action": (
            "SELECT count(*) FROM (SELECT action_id FROM decisions WHERE decided_at >= :since "
            "GROUP BY 1 HAVING count(*) > 1) d",
            "actions with more than one decision",
        ),
        "one_live_action_per_service": (
            "SELECT count(*) FROM (SELECT i.service_id FROM actions a JOIN incidents i "
            "ON i.id = a.incident_id WHERE a.state IN ('PROPOSED','APPROVED','EXECUTING') "
            "GROUP BY 1 HAVING count(*) > 1) d",
            "services with more than one live action",
        ),
        "no_stuck_jobs": (
            "SELECT count(*) FROM jobs WHERE status IN ('pending','running') "
            "AND next_run_at < now() - interval '3 minutes'",
            "jobs overdue by more than 3 minutes",
        ),
        "no_failed_jobs": (
            "SELECT count(*) FROM jobs WHERE status = 'failed' AND created_at >= :since",
            "failed jobs",
        ),
        "no_duplicate_alert_events": (
            "SELECT count(*) FROM (SELECT message_id FROM alert_events "
            "WHERE received_at >= :since GROUP BY 1 HAVING count(*) > 1) d",
            "Pub/Sub message IDs stored twice",
        ),
    }
    try:
        async with transaction(make_sessionmaker(engine)) as s:
            for name, (sql, what) in queries.items():
                params = {"since": since} if ":since" in sql else {}
                n = int((await s.execute(text(sql), params)).scalar_one())
                out.append(Check(name, n == 0, f"{n} {what}"))
    finally:
        await engine.dispose()
    return out


# ---------------------------------------------------------------- chaos

CHAOS_PLAN: list[tuple[float, list[str], str]] = [
    (200, ["docker", "kill", "rr-sim-worker-1"], "kill worker replica 1 (lease must recover)"),
    (230, ["docker", "start", "rr-sim-worker-1"], "start worker replica 1 again"),
    (330, ["docker", "restart", "rr-sim-executor-1"], "restart executor replica 1"),
    (
        420,
        ["docker", "restart", "rr-sim-api-1"],
        "restart API replica 1 (edge must route around it)",
    ),
    (520, ["docker", "kill", "rr-sim-worker-2"], "kill worker replica 2"),
    (545, ["docker", "start", "rr-sim-worker-2"], "start worker replica 2 again"),
]


async def chaos(log: list[str]) -> None:
    start = time.monotonic()
    for offset, cmd, what in CHAOS_PLAN:
        await asyncio.sleep(max(0.0, start + offset - time.monotonic()))
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        out, _ = await proc.communicate()
        line = f"+{offset:.0f}s {what}: exit {proc.returncode} {out.decode().strip()[:80]}"
        log.append(line)
        print(f"[chaos] {line}", flush=True)


# ---------------------------------------------------------------- main


async def register(database_url: str, projects: list[str]) -> None:
    engine = make_engine(database_url)
    try:
        async with transaction(make_sessionmaker(engine)) as s:
            for p in projects:
                await upsert_service(
                    s,
                    project=p,
                    region="us-central1",
                    env="staging",
                    name="checkout",
                    owner="payments-team",
                    rollback_enabled=True,
                    probe_id="checkout-synthetic",
                )
    finally:
        await engine.dispose()


async def run(
    scenarios: list[Scenario],
    *,
    api_url: str,
    cloud_url: str,
    database_url: str,
    backfill: int,
    warmup_s: float,
    with_chaos: bool,
    out_dir: Path,
    label: str,
) -> bool:
    started_at = datetime.now(UTC)
    api = RefereeClient(api_url, "sim-operator-a@example.com")
    second = RefereeClient(api_url, "sim-operator-b@example.com")
    cloud = CloudClient(cloud_url)
    await api.login()
    await second.login()

    baselines: dict[str, str] = {}
    for s in scenarios:
        baselines[s.id] = commit_sha()
        await cloud.create_service(
            s.project,
            rps=s.rps,
            backfill_minutes=backfill,
            baseline={
                "commit": baselines[s.id],
                "message": "release 2026.12.1",
                "author": "ci-bot",
            },
        )
    await register(database_url, [s.project for s in scenarios])
    print(
        f"created and registered {len(scenarios)} services; warming up {warmup_s:.0f}s", flush=True
    )
    await asyncio.sleep(warmup_s)

    index = IncidentIndex(api)
    index_task = asyncio.create_task(index.loop())
    await asyncio.wait_for(index.ready.wait(), timeout=120)
    chaos_log: list[str] = []
    chaos_task = asyncio.create_task(chaos(chaos_log)) if with_chaos else None

    async def staggered(i: int, s: Scenario) -> Obs:
        await asyncio.sleep(i * 5)
        return await Ctx(s, api, second, cloud, index, baselines[s.id]).run()

    results = await asyncio.gather(*(staggered(i, s) for i, s in enumerate(scenarios)))
    index_task.cancel()
    if chaos_task:
        chaos_task.cancel()
    for s, o in zip(scenarios, results, strict=True):
        score(s, o)
        await late_check(api, cloud, o)
    inv = await invariants(database_url, started_at)

    finished_at = datetime.now(UTC)
    payload = {
        "label": label,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "backfill_minutes": backfill,
        "chaos": chaos_log,
        "invariants": [asdict(c) for c in inv],
        "scenarios": [{**asdict(o), "passed": o.passed} for o in results],
    }
    md = render(payload, scenarios)
    write_results(out_dir, f"{started_at:%Y-%m-%d}-{label}", payload, md)
    print(md, flush=True)
    return all(o.passed for o in results) and all(c.passed for c in inv)


def write_results(out_dir: Path, stem: str, payload: Any, md: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{stem}.json").write_text(json.dumps(payload, indent=1, default=str))
    (out_dir / f"{stem}.md").write_text(md)


def render(payload: dict[str, Any], scenarios: list[Scenario]) -> str:
    by_id = {s.id: s for s in scenarios}
    rows = payload["scenarios"]
    passed = sum(1 for r in rows if r["passed"])
    hard_inv = all(c["passed"] for c in payload["invariants"])
    lines = [
        f"# Simulation run: {payload['label']}",
        "",
        f"{payload['started_at'][:19]}Z to {payload['finished_at'][:19]}Z. "
        f"Scenarios passed: **{passed}/{len(rows)}**. "
        f"Database invariants: **{'all hold' if hard_inv else 'VIOLATED'}**. "
        f"Synthetic baseline history: {payload['backfill_minutes']} min per service.",
        "",
        "| Scenario | Expected | Proposal | Action | Final | Writes | Cause / suspect | "
        "To proposal | To settle | Result |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        s = by_id[r["scenario"]]
        e = s.expect
        top = ((r.get("report") or {}).get("hypotheses") or [{}])[0]
        suspect = (r.get("report") or {}).get("suspect_revision")
        sus_ok = "bad" if suspect and suspect == r.get("new_revision") else (suspect or "none")
        finals = "/".join(sorted(e.final_states)) or "-"
        if e.final_if_proposed is not None:
            finals += f" (if proposed: {'/'.join(sorted(e.final_if_proposed))})"
        expected = (
            "no incident"
            if not e.incident
            else ("rollback" if e.proposal else "no rollback" if e.proposal is False else "either")
            + f", {e.operator}, {finals}"
        )
        t = r.get("timings") or {}
        failed = [c["name"] for c in r["checks"] if c["hard"] and not c["passed"]]
        lines.append(
            f"| {s.title} | {expected} | {'yes' if r.get('action') or t.get('proposed') else 'no'} "
            f"| {(r.get('action') or {}).get('state', '-')} | {r.get('final_state') or '-'} "
            f"| {r['cloud'].get('updates', '?')} | {top.get('cause', '-')} / {sus_ok} "
            f"| {_secs(t.get('proposed'))} | {_secs(t.get('settled'))} "
            f"| {_verdict(r, failed)} |"
        )
    lines += ["", "## Database invariants", ""]
    lines += [
        f"- {'ok' if c['passed'] else 'VIOLATED'}: {c['name']} ({c['detail']})"
        for c in payload["invariants"]
    ]
    if payload["chaos"]:
        lines += ["", "## Chaos", ""] + [f"- {c}" for c in payload["chaos"]]
    lines += ["", "## Timelines", ""]
    for r in rows:
        lines.append(f"### {by_id[r['scenario']].title} (`{r['scenario']}`)")
        lines.append("")
        lines.append(f"_{by_id[r['scenario']].why}_")
        lines.append("")
        lines += [f"    {ev}" for ev in r["events"]]
        reasons = (r.get("policy") or {}).get("reasons") or []
        if reasons:
            lines.append("")
            lines.append("Policy said: " + "; ".join(x.removeprefix("Blocked: ") for x in reasons))
        soft = [c for c in r["checks"] if not c["hard"]]
        if soft:
            lines.append("")
            lines.append(
                "Diagnosis: "
                + ", ".join(
                    f"{c['name']} {'ok' if c['passed'] else 'off'} ({c['detail']})" for c in soft
                )
            )
        lines.append("")
    return "\n".join(lines) + "\n"


def _verdict(r: dict[str, Any], failed: list[str]) -> str:
    if r["passed"]:
        return "pass"
    return "FAIL: " + ", ".join(failed) + (f" ({r['error']})" if r.get("error") else "")


def _secs(v: float | None) -> str:
    return "-" if v is None else f"{v:.0f}s"
