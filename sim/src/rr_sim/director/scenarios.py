"""The scenarios: what gets deployed, what breaks, what the operator does, what must happen.

Each scenario runs against its own registered service (project ``sim-<id>``) in the
simulated region, with its own customer load, so all of them run at once against one
referee deployment. The expectation is written down before the run; the runner checks
it against the referee's API *and* against the region's actual traffic split.

Hard checks decide pass/fail: whether an incident opened, whether a rollback was
proposed and applied, the final action and incident states, how many traffic writes
reached the region, and that nothing was marked RESOLVED while checkout still failed.
Diagnosis quality (cause, suspect) is reported but scored separately, because the
policy engine, not the diagnosis, is what gates a rollback.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from rr_sim.director.run import Ctx

Operator = Literal["approve", "reject", "ignore", "double_approve"]
Hook = Callable[["Ctx"], Awaitable[None]]

KEYERROR = "KeyError: 'shipping_tier' at checkout/pricing.py:88 in apply_shipping"


@dataclass(frozen=True)
class Expect:
    incident: bool = True
    proposal: bool | None = True  # None: either is acceptable
    operator: Operator = "approve"
    action_states: frozenset[str] | None = None  # final action state, if an action exists
    final_states: frozenset[str] = frozenset({"RESOLVED"})
    updates: int | None = None  # traffic writes the referee made through Run Admin
    causes: frozenset[str] | None = None  # acceptable top causes (soft)
    suspect_is_bad: bool = False  # the suspect must be the bad revision (soft)
    # For proposal=None: what must follow when the referee does propose.
    final_if_proposed: frozenset[str] | None = None
    updates_if_proposed: int | None = None


@dataclass
class Scenario:
    id: str
    title: str
    why: str
    expect: Expect
    rps: float = 2.5
    deploy: dict[str, object] | None = None  # the commit that starts the scenario
    after_deploy: Hook | None = None  # runs right after the deploy
    before_decision: Hook | None = None  # runs once a proposal exists, before deciding
    after_apply: Hook | None = None  # runs once the rollback is APPLIED
    watch_minutes: float = 0.0  # for scenarios that expect no incident
    tags: list[str] = field(default_factory=list)

    @property
    def project(self) -> str:
        return f"sim-{self.id.replace('_', '-')}"


def bad_commit(fault: float = 0.25, percent: int = 30, **extra: object) -> dict[str, object]:
    return {
        "message": "pricing: derive shipping tier from cart metadata",
        "author": "dev-a@example.com",
        "behavior": {"fault_rate": fault, "fault_message": KEYERROR},
        "percent": percent,
        **extra,
    }


# ---------------------------------------------------------------- hooks


async def _concurrent_deploy(ctx: Ctx) -> None:
    """A teammate ships a hotfix (and moves traffic) while the proposal waits."""
    rev = await ctx.cloud.deploy(
        ctx.s.project,
        message="hotfix: guard missing shipping tier",
        author="dev-b@example.com",
        percent=20,
    )
    ctx.note(f"teammate deployed {rev} at 20% while the proposal was pending")


async def _timeout_next_update(ctx: Ctx) -> None:
    await ctx.cloud.patch(ctx.s.project, faults={"timeout_next_update": True})
    ctx.note("Run Admin will apply the next traffic update but answer after the caller gives up")


async def _dependency_degrades(ctx: Ctx) -> None:
    await ctx.cloud.patch(ctx.s.project, dependency={"error_rate": 0.08})
    ctx.note("payments dependency started failing 8% of charges right after the rollback")


async def _dependency_outage_later(ctx: Ctx) -> None:
    await asyncio.sleep(150)
    await ctx.cloud.patch(ctx.s.project, dependency={"error_rate": 0.15})
    ctx.note("payments dependency started failing 15% of charges for every revision")


async def _telemetry_goes_down(ctx: Ctx) -> None:
    await asyncio.sleep(60)
    await ctx.cloud.patch(ctx.s.project, faults={"telemetry_down": True})
    ctx.note("telemetry backend went down (every read answers 503)")


async def _metric_gap(ctx: Ctx) -> None:
    from datetime import timedelta

    from rr_sim.cloud.model import minute_of, now_utc

    start = minute_of(now_utc()) - timedelta(minutes=12)
    await ctx.cloud.patch(
        ctx.s.project,
        faults={
            "gap_from": start.isoformat(),
            "gap_to": (start + timedelta(minutes=2)).isoformat(),
        },
    )
    ctx.note("2 minutes of baseline metric points are missing")


async def _promote_later(ctx: Ctx) -> None:
    await asyncio.sleep(180)
    state = await ctx.cloud.state(ctx.s.project)
    newest = state["service"]["revisions"][-1]["name"]
    await ctx.cloud.set_traffic(ctx.s.project, {newest: 100})
    ctx.note(f"canary {newest} promoted to 100%")


# ---------------------------------------------------------------- the matrix

RESOLVED = frozenset({"RESOLVED"})
ESCALATED = frozenset({"ESCALATED"})
REGRESSION = frozenset({"revision_regression"})

SCENARIOS: list[Scenario] = [
    Scenario(
        id="bad_canary",
        title="Bad commit on a 30% canary",
        why="The case the product exists for: roll back, then prove recovery.",
        deploy=bad_commit(),
        expect=Expect(
            action_states=frozenset({"APPLIED"}),
            final_states=RESOLVED,
            updates=1,
            causes=REGRESSION,
            suspect_is_bad=True,
        ),
    ),
    Scenario(
        id="bad_config",
        title="Same image, rotated payments key",
        why="A config change lives on the revision, so rolling traffic back undoes it.",
        deploy={
            "message": "config: rotate payments API key",
            "author": "dev-c@example.com",
            "behavior": {"payments_api_key": "sim-key-2-unapplied"},
            "percent": 30,
            "same_commit_as_stable": True,
        },
        expect=Expect(
            action_states=frozenset({"APPLIED"}),
            final_states=RESOLVED,
            updates=1,
            causes=frozenset({"config_change", "revision_regression"}),
            suspect_is_bad=True,
        ),
    ),
    Scenario(
        id="dependency_after_deploy",
        title="Payments outage minutes after a clean canary",
        why="The false-rollback trap: a deploy is nearby, but every revision is failing.",
        deploy={"message": "ui: new order summary copy", "percent": 50},
        after_deploy=_dependency_outage_later,
        expect=Expect(
            proposal=False,
            operator="ignore",
            final_states=ESCALATED,
            updates=0,
            causes=frozenset({"shared_dependency", "unknown"}),
        ),
    ),
    Scenario(
        id="full_rollout_bad",
        title="Bad commit rolled straight to 100%",
        why=(
            "The plan's own example is a 100% -> 0% rollback, so proposing is right when the old "
            "revision has same-window evidence (it served the deploy minute cleanly); with none "
            "the referee must escalate. If it proposes, the rollback must prove recovery."
        ),
        deploy=bad_commit(percent=100),
        expect=Expect(
            proposal=None,
            final_states=ESCALATED,
            updates=0,
            final_if_proposed=frozenset({"RESOLVED"}),
            updates_if_proposed=1,
            causes=REGRESSION,
            suspect_is_bad=True,
        ),
    ),
    Scenario(
        id="low_traffic",
        title="Real regression on a nearly idle service",
        why="Rolling back is not wrong, but recovery can never be confirmed on so few requests.",
        rps=0.05,
        deploy=bad_commit(fault=0.5, percent=50),
        expect=Expect(
            proposal=None,
            final_states=ESCALATED,
            updates=None,
            causes=REGRESSION,
        ),
    ),
    Scenario(
        id="concurrent_deploy",
        title="Teammate deploys while the proposal waits",
        why="The approved change was computed for a service that no longer exists.",
        deploy=bad_commit(),
        before_decision=_concurrent_deploy,
        expect=Expect(
            action_states=frozenset({"STALE"}),
            final_states=ESCALATED,
            updates=0,
            causes=REGRESSION,
        ),
    ),
    Scenario(
        id="timeout_after_apply",
        title="Run Admin applies the rollback but the call times out",
        why="The executor must read back and reconcile, never send the write twice.",
        deploy=bad_commit(),
        before_decision=_timeout_next_update,
        expect=Expect(action_states=frozenset({"APPLIED"}), final_states=RESOLVED, updates=1),
    ),
    Scenario(
        id="rollback_not_enough",
        title="Rollback lands, then the dependency degrades",
        why="Verification must fail the recovery instead of trusting the rollback.",
        deploy=bad_commit(),
        after_apply=_dependency_degrades,
        expect=Expect(action_states=frozenset({"APPLIED"}), final_states=ESCALATED, updates=1),
    ),
    Scenario(
        id="healthy_deploy",
        title="Clean canary promoted to 100%",
        why="No incident means no work: the loop must stay quiet.",
        deploy={"message": "perf: cache tax tables", "percent": 30},
        after_deploy=_promote_later,
        watch_minutes=8,
        expect=Expect(incident=False, proposal=False, operator="ignore", final_states=frozenset()),
    ),
    Scenario(
        id="telemetry_outage",
        title="Telemetry backend down during the incident",
        why="Never act on a partial picture.",
        deploy=bad_commit(),
        after_deploy=_telemetry_goes_down,
        expect=Expect(proposal=False, operator="ignore", final_states=ESCALATED, updates=0),
    ),
    Scenario(
        id="metric_gap",
        title="Baseline metrics have a 2-minute hole",
        why="Missing points are missing evidence, not quiet minutes.",
        deploy=bad_commit(),
        after_deploy=_metric_gap,
        expect=Expect(proposal=False, operator="ignore", final_states=ESCALATED, updates=0),
    ),
    Scenario(
        id="operator_rejects",
        title="Operator rejects the proposal",
        why="A human no is final: nothing changes.",
        deploy=bad_commit(),
        expect=Expect(
            operator="reject",
            action_states=frozenset({"REJECTED"}),
            final_states=ESCALATED,
            updates=0,
        ),
    ),
    Scenario(
        id="proposal_expires",
        title="Nobody answers the proposal",
        why="An approval window that lapses must not leave a live button behind.",
        deploy=bad_commit(),
        expect=Expect(
            operator="ignore",
            action_states=frozenset({"EXPIRED"}),
            final_states=ESCALATED,
            updates=0,
        ),
    ),
    Scenario(
        id="double_approve",
        title="Two operators click approve 20 times at once",
        why="One decision, one traffic write, whatever the clicking.",
        deploy=bad_commit(),
        expect=Expect(
            operator="double_approve",
            action_states=frozenset({"APPLIED"}),
            final_states=RESOLVED,
            updates=1,
        ),
    ),
]


def by_id(ids: list[str] | None) -> list[Scenario]:
    if not ids:
        return SCENARIOS
    known = {s.id: s for s in SCENARIOS}
    missing = [i for i in ids if i not in known]
    if missing:
        raise SystemExit(f"unknown scenarios {missing}; known: {sorted(known)}")
    return [known[i] for i in ids]
