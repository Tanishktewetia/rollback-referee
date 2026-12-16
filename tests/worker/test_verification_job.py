"""Verification after a rollback, and after an alert that closed on its own."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from rr_db.models import AuditEvent, Incident, VerificationRun
from rr_executor.executor import ExecutorDeps
from rr_worker.investigation import WorkerDeps
from tests.flows import approve, drive, investigate, post_fixture_alert, proposal

pytestmark = pytest.mark.integration


async def _rollback(
    deps: WorkerDeps, executor: ExecutorDeps, fixture: str
) -> tuple[Incident, VerificationRun]:
    inc = await investigate(deps, fixture)
    await approve(deps, await proposal(deps, inc))
    await drive(deps, executor, 20)
    async with deps.sessions() as s:
        inc2 = await s.get(Incident, inc.id)
        run = (await s.execute(select(VerificationRun))).scalar_one()
    assert inc2 is not None
    return inc2, run


async def test_rollback_that_works_resolves(deps: WorkerDeps, executor: ExecutorDeps) -> None:
    inc, run = await _rollback(deps, executor, "revision_regression_01")
    assert run.outcome == "recovered" and inc.state == "RESOLVED" and inc.resolved_at
    assert run.action_id is not None
    assert all(w["start"] >= run.observe_from.isoformat() for w in run.windows)
    assert run.finished_at is not None
    assert run.finished_at >= run.observe_from.replace(second=0) + __import__("datetime").timedelta(
        minutes=6
    )
    async with deps.sessions() as s:
        events = (
            (await s.execute(select(AuditEvent.event_type).order_by(AuditEvent.seq)))
            .scalars()
            .all()
        )
    assert events[-3:] == ["verification_window", "verification_completed", "incident_resolved"]
    assert events.count("verification_window") >= 3


async def test_errors_that_persist_after_rollback_escalate(
    deps: WorkerDeps, executor: ExecutorDeps
) -> None:
    inc, run = await _rollback(deps, executor, "revision_regression_04")
    assert run.outcome == "recovery_failed" and inc.state == "ESCALATED"
    assert inc.escalation_reason and inc.escalation_reason.startswith("recovery failed")


async def test_night_traffic_cannot_confirm(deps: WorkerDeps, executor: ExecutorDeps) -> None:
    inc, run = await _rollback(deps, executor, "revision_regression_05")
    assert run.outcome == "inconclusive_low_traffic" and inc.state == "ESCALATED"
    assert inc.escalation_reason and "cannot confirm" in inc.escalation_reason


async def test_alert_that_clears_on_its_own_is_verified_not_rolled_back(
    deps: WorkerDeps, executor: ExecutorDeps
) -> None:
    inc = await investigate(deps, "concurrent_change_03")
    await post_fixture_alert(deps, "concurrent_change_03", message_id="close", state="closed")
    await drive(deps, executor, 20)
    async with deps.sessions() as s:
        inc2 = await s.get(Incident, inc.id)
        run = (await s.execute(select(VerificationRun))).scalar_one()
    assert inc2 is not None and inc2.state == "RESOLVED"
    assert run.action_id is None and run.outcome == "recovered"


async def test_5xx_points_that_arrive_late_stop_a_resolve(
    deps: WorkerDeps, executor: ExecutorDeps
) -> None:
    """EC-POL-019: a clean-looking minute whose 5xx point is late must not resolve.

    The first time the stored windows show three clean minutes (where one read used to
    be enough to resolve), the wrapped telemetry starts returning the 5xx points of the
    newest of those minutes and every later one, as if they had been delayed.
    """
    from datetime import datetime

    from rr_domain.schemas import RevisionSeries

    inc = await investigate(deps, "concurrent_change_03")
    real = deps.telemetry
    late: dict[str, datetime] = {}

    def telemetry(incident: Incident, applied_at: datetime | None) -> object:
        inner = real(incident, applied_at)

        class LateErrors:
            async def request_series(self, *args: object) -> list[RevisionSeries]:
                series = await inner.request_series(*args)  # type: ignore[arg-type]
                if "from" not in late:
                    return series
                return [
                    s.model_copy(
                        update={
                            "points": [
                                p.model_copy(update={"errors_5xx": p.requests // 2})
                                if p.start >= late["from"]
                                else p
                                for p in s.points
                            ]
                        }
                    )
                    for s in series
                ]

            async def probe_results(self, *args: object) -> object:
                return await inner.probe_results(*args)  # type: ignore[arg-type]

        return LateErrors()

    deps.telemetry = telemetry  # type: ignore[assignment]
    await post_fixture_alert(deps, "concurrent_change_03", message_id="close", state="closed")
    states = []
    for _ in range(25):
        await drive(deps, executor, 1)
        async with deps.sessions() as s:
            inc2 = await s.get(Incident, inc.id)
            run = (await s.execute(select(VerificationRun))).scalar_one_or_none()
        assert inc2 is not None
        states.append(inc2.state)
        newest = (run.windows if run else [])[-3:]
        if (
            "from" not in late
            and len(newest) == 3
            and all(w["requests"] and not w["missing"] and w["error_rate_pct"] < 1 for w in newest)
        ):
            late["from"] = datetime.fromisoformat(newest[-1]["start"])
        if inc2.state != "VERIFYING" and run is not None:
            break
    assert "from" in late, states
    assert run is not None and run.outcome == "recovery_failed", (run and run.reasons, states)
    assert inc2.state == "ESCALATED"
