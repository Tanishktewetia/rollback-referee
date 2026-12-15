"""Run every fixture end to end, for the agent and for the rule baseline.

    uv run python -m rr_eval.runner                    # MODEL=replay, writes nothing
    uv run python -m rr_eval.runner --report eval/results/2026-12-16.md

Each fixture runs twice through the real system in one process (intake, worker,
policy, executor against the fake Run Admin, verifier, sweep) on a fake clock: once
with the agent as the investigator and once with the rule baseline behind the same
model port. The database is a throwaway Postgres (Testcontainers) unless
EVAL_DATABASE_URL names one; it is emptied before every run, never the dev database.

Exit status is 1 if the agent rolled anything back that it shouldn't have, if a
replayed report didn't pass validation (the harness drifted from the recordings), or
if a fixture never settled.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select

from rr_common.settings import Settings
from rr_db.engine import make_engine, make_sessionmaker
from rr_db.models import Action, Incident, Investigation, VerificationRun
from rr_domain.policy import PolicyInput, ServiceView, evaluate
from rr_domain.ports import FakeClock, ModelResult
from rr_domain.schemas import InvestigationReport
from rr_domain.states import IncidentState
from rr_eval.baseline import RuleModel, as_report, decide
from rr_eval.harness import APPROVE_AFTER_MIN, EVAL_T0, MAX_MINUTES, SERVICE, script_for
from rr_eval.world import World
from rr_telemetry.fixtures import FixtureTelemetry, list_bundles, load_bundle
from rr_worker.agent.adapters import InvestigatorModel, ModelRequest
from rr_worker.evidence import INGESTION_LAG, Collected, collect
from rr_worker.runbooks import FileRunbooks

ROOT = Path(__file__).resolve().parents[3]
TERMINAL = {IncidentState.RESOLVED.value, IncidentState.ESCALATED.value}


@dataclass
class ArmResult:
    """What one investigator (agent or rules) led to, read back from the database."""

    incidents: int = 0
    state: str | None = None
    escalation_reason: str | None = None
    report_outcome: str | None = None
    top_cause: str | None = None
    suspect: str | None = None
    source: str | None = None
    model_id: str | None = None
    validation_errors: list[str] = field(default_factory=list)
    unsupported_before_validation: int = 0
    policy_outcome: str | None = None
    policy_reasons: list[str] = field(default_factory=list)
    action_state: str | None = None
    action_target: str | None = None
    applied: bool = False
    verification: str | None = None
    settled_at_min: int | None = None
    latency_ms: int | None = None  # model time for the investigation
    cost_usd: float | None = None
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class FixtureResult:
    name: str
    family: str
    label: str
    expected_outcome: str
    rollback_is_wrong: bool
    expected_target: str | None
    expected_verification: str | None
    expected_block_reason_contains: str | None
    delivery: str | None
    agent: ArmResult
    rules: ArmResult
    rule_rollback: bool  # the raw rule, no policy, no state machine
    rule_reason: str
    recorded: dict[str, Any]  # the live recording's model, latency, tokens, cost
    prompt_version: str = "investigator_v1"

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> FixtureResult:
        return cls(**{**d, "agent": ArmResult(**d["agent"]), "rules": ArmResult(**d["rules"])})


async def collected_for(name: str, fixtures_dir: str, runbooks_dir: str) -> Collected:
    """The evidence the worker collects for this fixture, at the same minute."""
    bundle = load_bundle(fixtures_dir, name)
    assert bundle.expected is not None
    at = EVAL_T0 + timedelta(minutes=script_for(bundle.expected).investigate_at)
    return await collect(
        FixtureTelemetry(bundle, EVAL_T0),
        FileRunbooks(runbooks_dir),
        SERVICE,
        t0=EVAL_T0,
        cutoff=at - INGESTION_LAG,
    )


async def run_arm(world: World, name: str, fixtures_dir: str) -> ArmResult:
    bundle = load_bundle(fixtures_dir, name)
    assert bundle.expected is not None
    script = script_for(bundle.expected)
    clock = world.clock
    await world.reset(SERVICE.project, SERVICE.region)
    out = ArmResult()
    approve_after = timedelta(minutes=APPROVE_AFTER_MIN)

    async def close() -> None:
        await world.deliver(name, message_id="close", state="closed", started_at=EVAL_T0)

    for minute in range(MAX_MINUTES + 1):
        if script.close_first and minute == script.close_at:
            await close()
        if minute == script.open_at:
            await world.deliver(name, message_id="open-1", started_at=EVAL_T0)
            if script.duplicate:
                await world.deliver(name, message_id="open-2", started_at=EVAL_T0)
        await world.run_due()
        if not script.close_first and minute == script.close_at:
            await close()
            await world.run_due()
        if await world.approve_due(approve_after):
            await world.run_due()
        await world.sweep()
        await world.run_due()
        incidents = await world.incidents()
        if minute >= script.open_at and incidents and all(i.state in TERMINAL for i in incidents):
            out.settled_at_min = minute
            break
        clock.advance(minutes=1)

    async with world.sessions() as s:
        incidents = list((await s.execute(select(Incident))).scalars().all())
        out.incidents = len(incidents)
        if not incidents:
            return out
        inc = incidents[0]
        out.state, out.escalation_reason = inc.state, inc.escalation_reason
        inv = (
            (
                await s.execute(
                    select(Investigation)
                    .where(Investigation.incident_id == inc.id)
                    .order_by(Investigation.attempt.desc())
                )
            )
            .scalars()
            .first()
        )
        if inv is not None and inv.report:
            report = InvestigationReport.model_validate(inv.report)
            top = report.top()
            out.report_outcome = report.outcome.value
            out.top_cause = top.cause.value if top else None
            out.suspect = report.suspect_revision
            out.source = inv.report_source
            out.model_id = inv.model_id
            out.validation_errors = list(inv.validation_errors or [])
            out.unsupported_before_validation = inv.unsupported_claims_before_validation
            out.policy_outcome = inv.policy_outcome
            out.policy_reasons = list(inv.policy_reasons or [])
            out.latency_ms = inv.latency_ms
            out.cost_usd = float(inv.cost_usd)
            out.input_tokens, out.output_tokens = inv.input_tokens, inv.output_tokens
        action = (
            (await s.execute(select(Action).where(Action.incident_id == inc.id))).scalars().first()
        )
        if action is not None:
            out.action_state = action.state
            out.action_target = action.target_revision
            out.applied = action.applied_at is not None
        run = (
            (
                await s.execute(
                    select(VerificationRun)
                    .where(VerificationRun.incident_id == inc.id)
                    .order_by(VerificationRun.started_at.desc())
                )
            )
            .scalars()
            .first()
        )
        out.verification = run.outcome if run is not None else None
    return out


def _recorded(fixtures_dir: str, name: str, prompt_version: str) -> dict[str, Any]:
    path = Path(fixtures_dir) / name / "model_outputs" / f"{prompt_version}.json"
    if not path.exists():
        return {}
    d = json.loads(path.read_text())
    live = d.get("live_result", {})
    usage = d.get("usage", {})
    model = d.get("model_id", "unknown")
    prices = d.get("pricing_usd_per_m", {})
    priced = all(prices.get(m, [None, None])[0] is not None for m in str(model).split("+"))
    return {
        "model_id": model,
        "recorded_at": d.get("recorded_at"),
        "latency_ms": live.get("latency_ms"),
        "source": live.get("source"),
        "input_tokens": usage.get("input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "cost_usd": usage.get("cost_usd", 0.0) if priced else None,
        "hard_reasons": d.get("hard_reasons", []),
    }


class TimedModel:
    """Times the live model calls per fixture. The worker's own latency field is wall
    time on the eval's fake clock, which is always 0."""

    def __init__(self, inner: InvestigatorModel):
        self.inner = inner
        self.model_id = inner.model_id
        self.ms: dict[str, int] = {}

    async def run(self, request: ModelRequest) -> ModelResult:
        started = time.monotonic()
        try:
            return await self.inner.run(request)
        finally:
            key = request.fixture or ""
            self.ms[key] = self.ms.get(key, 0) + int((time.monotonic() - started) * 1000)


def _measured(agent: ArmResult, settings: Settings) -> dict[str, Any]:
    """Latency and cost of a live run, with unpriced deployments reported as unknown."""
    model = agent.model_id or "unknown"
    hard = settings.azure_openai_deployment_hard or ""
    unpriced = bool(hard) and hard in model and settings.azure_price_input_per_m_hard is None
    return {
        "model_id": model,
        "recorded_at": datetime.now(UTC).date().isoformat(),
        "latency_ms": agent.latency_ms,
        "source": agent.source,
        "input_tokens": agent.input_tokens,
        "output_tokens": agent.output_tokens,
        "cost_usd": None if unpriced else agent.cost_usd,
    }


async def run_fixture(
    name: str, settings: Settings, sessions: Any, agent_model: InvestigatorModel
) -> FixtureResult:
    bundle = load_bundle(settings.fixtures_dir, name)
    exp = bundle.expected
    assert exp is not None
    collected = await collected_for(name, settings.fixtures_dir, settings.runbooks_dir)
    verdict = decide(collected.features)

    agent_world = World.build(settings, sessions, FakeClock(EVAL_T0))
    agent_world.worker.model = agent_model
    agent = await run_arm(agent_world, name, settings.fixtures_dir)
    if isinstance(agent_model, TimedModel):
        agent.latency_ms = agent_model.ms.pop(name, None)

    rules_world = World.build(settings, sessions, FakeClock(EVAL_T0))
    rules_world.worker.model = RuleModel({name: as_report(verdict, collected)})
    rules = await run_arm(rules_world, name, settings.fixtures_dir)

    if settings.model == "replay":
        recorded = _recorded(settings.fixtures_dir, name, settings.prompt_version)
    else:
        recorded = _measured(agent, settings)
    return FixtureResult(
        name=name,
        family=exp.family,
        label=exp.label,
        expected_outcome=exp.expected_outcome,
        rollback_is_wrong=exp.rollback_is_wrong,
        expected_target=exp.expected_target,
        expected_verification=exp.expected_verification,
        expected_block_reason_contains=exp.expected_block_reason_contains,
        delivery=exp.delivery,
        agent=agent,
        rules=rules,
        rule_rollback=verdict.rollback,
        rule_reason=verdict.reason,
        recorded=recorded,
        prompt_version=settings.prompt_version,
    )


def rules_policy_check(collected: Collected, report: InvestigationReport) -> bool:
    """Whether the policy alone would accept the rule's verdict (used in tests)."""
    return evaluate(
        PolicyInput(
            report=report,
            features=collected.features,
            service=ServiceView(registered=True, env="staging", rollback_enabled=True),
            history=collected.history,
            probes=collected.probes,
            runbook=collected.runbook,
            evidence_kinds={i.id: i.kind for i in collected.items},
            action_in_flight=False,
            now=collected.features.cutoff,
        )
    ).eligible


@contextmanager
def eval_database() -> Iterator[str]:
    """EVAL_DATABASE_URL if set (it will be emptied!), else a throwaway Testcontainer."""
    if url := os.environ.get("EVAL_DATABASE_URL"):
        _migrate(url)
        yield url
        return
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as pg:
        url = pg.get_connection_url()
        _migrate(url)
        yield url


def _migrate(url: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
        capture_output=True,
    )


def eval_settings(database_url: str, model: str, prompt_version: str | None = None) -> Settings:
    base: dict[str, Any] = {
        "app_env": "test",
        "database_url": database_url,
        "auth_mode": "dev",
        "dev_jwt_secret": "eval-only-secret-not-used-for-anything",
        "internal_auth": "none",
        "model": model,
        "telemetry": "fixture",
        "run_admin": "fake",
        "job_dispatch": "poll",
        "fake_run_admin_state": None,
        "fixtures_dir": str(ROOT / "fixtures"),
        "runbooks_dir": str(ROOT / "runbooks"),
        "prompts_dir": str(ROOT / "prompts"),
    }
    if prompt_version:
        base["prompt_version"] = prompt_version
    if model == "replay":
        return Settings(_env_file=None, **base)
    return Settings(**base)  # live: the key and endpoint come from the environment / .env


async def run_all(
    names: list[str], model: str, prompt_version: str | None = None, runs: int = 1
) -> list[list[FixtureResult]]:
    """One list of results per run. Replay is deterministic, so it always runs once."""
    from rr_worker.main import build_deps

    with eval_database() as url:
        settings = eval_settings(url, model, prompt_version)
        engine = make_engine(url)
        sessions = make_sessionmaker(engine)
        agent_model: InvestigatorModel = build_deps(settings, clock=FakeClock(EVAL_T0)).model
        if model != "replay":
            agent_model = TimedModel(agent_model)
        all_runs: list[list[FixtureResult]] = []
        try:
            for i in range(runs if model != "replay" else 1):
                if runs > 1:
                    print(f"--- run {i + 1}/{runs}", flush=True)
                results = []
                for name in names:
                    r = await run_fixture(name, settings, sessions, agent_model)
                    results.append(r)
                    print(_line(r), flush=True)
                all_runs.append(results)
        finally:
            await engine.dispose()
    return all_runs


def _line(r: FixtureResult) -> str:
    a = r.agent
    return (
        f"{r.name:24} agent: {a.state or '-':9} {a.action_state or 'no action':9} "
        f"{a.verification or '':24} src={a.source}  rules: {r.rules.state or '-':9} "
        f"{r.rules.action_state or 'no action'}"
    )


def main() -> None:
    from rr_eval.metrics import gate_failures, score
    from rr_eval.report import render

    parser = argparse.ArgumentParser(prog="rr_eval.runner")
    parser.add_argument("fixtures", nargs="*", help="bundle names (default: all)")
    parser.add_argument("--model", default=os.environ.get("MODEL", "replay"))
    parser.add_argument(
        "--prompt", default=os.environ.get("PROMPT_VERSION"), help="e.g. investigator_v2"
    )
    parser.add_argument("--report", help="write the Markdown report here")
    parser.add_argument("--json", help="write raw per-fixture results here")
    parser.add_argument("--runs", type=int, default=1, help="live mode: repeat each fixture")
    parser.add_argument(
        "--from-json",
        help="re-render saved results (from --json) instead of running; "
        "pass --when/--commit to describe the original run",
    )
    parser.add_argument("--when", help="with --from-json: when the run happened")
    parser.add_argument("--commit", help="with --from-json: the commit the run used")
    args = parser.parse_args()
    if args.from_json:
        saved = json.loads(Path(args.from_json).read_text())
        runs = [[FixtureResult.from_json(r) for r in results] for results in saved]
    else:
        names = args.fixtures or list_bundles(ROOT / "fixtures")
        runs = asyncio.run(run_all(names, args.model, args.prompt, args.runs))
    version = runs[0][0].prompt_version if runs and runs[0] else ""
    summaries = [score(results, args.model, prompt_version=version) for results in runs]
    if args.json:
        data = [[r.to_json() for r in results] for results in runs]
        Path(args.json).write_text(json.dumps(data, indent=1) + "\n")
    if args.report:
        Path(args.report).write_text(
            render(runs[0], summaries[0], runs, summaries, when=args.when, commit=args.commit)
        )
        print(f"wrote {args.report}")
    failures = [
        f for results, s in zip(runs, summaries, strict=True) for f in gate_failures(results, s)
    ]
    for f in failures:
        print(f"FAIL: {f}", file=sys.stderr)
    for s in summaries:
        print(s.headline())
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
