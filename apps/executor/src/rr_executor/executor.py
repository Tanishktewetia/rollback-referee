"""Execute an approved action, and reconcile one whose outcome is unknown.

Execute (plan steps 1-5):

1. Claim the job. APPROVED -> EXECUTING and the incident -> REMEDIATING, committed
   before any call to Google Cloud.
2. GetService. If the etag or the traffic split differs from the proposal snapshot, the
   action is STALE and the incident escalates: someone else changed the service, and
   their change wins.
3. UpdateService with the new traffic and the snapshot etag, so the provider rejects the
   write if the service changed in between. The operation name is stored.
4. Wait for the operation (120 s).
5. A timeout or an unknown error is never retried blindly: the action becomes UNKNOWN
   and reconciliation decides.

Reconcile (an UNKNOWN action):

- operation done and traffic equals after_traffic   -> APPLIED, start verification
- traffic still equals before_traffic, etag the same -> retry the update once
- anything else (neither split, or the etag moved)  -> STALE, escalate
- operation failed                                   -> FAILED, escalate
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from rr_common.logging import bind_context, get_logger
from rr_common.settings import Settings
from rr_db import jobs
from rr_db.engine import transaction
from rr_db.models import Action, AuditEvent, Incident, Service
from rr_db.repositories import Conflict, audit, service_ref, transition_action, transition_incident
from rr_domain.ports import (
    Clock,
    EtagMismatch,
    Operation,
    RunAdminError,
    RunAdminPort,
    RunAdminTimeout,
    ServiceRef,
)
from rr_domain.proposal import describe_change
from rr_domain.schemas import ServiceSnapshot, TrafficTarget
from rr_domain.states import ActionState, IncidentState

log = get_logger(__name__)

OPERATION_TIMEOUT_S = 120.0
RECONCILE_AFTER = timedelta(seconds=30)
# An action still UNKNOWN this long after the attempt needs a human: the rollback may or
# may not be live, and Run Admin keeps refusing to say (ADR 0013).
ESCALATE_UNKNOWN_AFTER = timedelta(minutes=10)

RunAdminFactory = Callable[[Incident, Service], RunAdminPort]


@dataclass
class ExecutorDeps:
    settings: Settings
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock
    run_admin: RunAdminFactory


def split(traffic: list[Any]) -> dict[str, int]:
    """A traffic list as {revision: percent}, ignoring 0% entries."""
    out: dict[str, int] = {}
    for t in traffic:
        rev, pct = (t["revision"], t["percent"]) if isinstance(t, dict) else (t.revision, t.percent)
        if pct > 0:
            out[rev] = out.get(rev, 0) + int(pct)
    return out


def verify_dedup_key(incident_id: uuid.UUID, action_id: uuid.UUID) -> str:
    return f"verify:{incident_id}:action-{action_id}"


def reconcile_dedup_key(action_id: uuid.UUID, n: int) -> str:
    return f"reconcile:{action_id}:{n}"


@dataclass
class Loaded:
    action: Action
    incident: Incident
    service: Service
    ref: ServiceRef


async def _load(s: AsyncSession, action_id: uuid.UUID) -> Loaded | None:
    action = await s.get(Action, action_id, with_for_update=True)
    if action is None:
        return None
    incident = await s.get(Incident, action.incident_id, with_for_update=True)
    service = await s.get(Service, action.service_id)
    assert incident is not None and service is not None
    return Loaded(action, incident, service, service_ref(service))


# ----------------------------------------------------------------- execute


async def run_execute(deps: ExecutorDeps, job: jobs.ClaimedJob) -> None:
    action_id = uuid.UUID(job.payload["action_id"])
    bind_context(action_id=action_id, job_id=job.id)
    now = deps.clock.now()
    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        loaded = await _load(s, action_id)
        if loaded and await _recover_interruption(s, job, loaded.action, now):
            return
        if loaded is None or loaded.action.state != ActionState.APPROVED.value:
            await jobs.complete(s, job, now)
            return
        a, inc = loaded.action, loaded.incident
        if inc.state not in (
            IncidentState.AWAITING_APPROVAL.value,
            IncidentState.REMEDIATING.value,
        ):
            await _stale(
                s,
                a,
                inc,
                f"incident moved to {inc.state} before execution",
                now,
                ActionState.APPROVED,
            )
            await jobs.complete(s, job, now)
            return
        await transition_action(
            s, a.id, expected=ActionState.APPROVED, new=ActionState.EXECUTING, now=now
        )
        if inc.state == IncidentState.AWAITING_APPROVAL.value:
            await transition_incident(
                s,
                inc.id,
                expected=IncidentState.AWAITING_APPROVAL,
                new=IncidentState.REMEDIATING,
                now=now,
            )
        await audit(
            s,
            incident_id=inc.id,
            actor="executor",
            event_type="execution_started",
            now=now,
            details={"action_id": str(a.id), "attempt": job.attempts},
            correlation_id=str(job.id),
        )
        before, after, etag = a.before_traffic, a.after_traffic, a.service_etag
        admin = deps.run_admin(inc, loaded.service)
        ref = loaded.ref

    await _apply(deps, job, action_id, admin, ref, before, after, etag)


async def _apply(
    deps: ExecutorDeps,
    job: jobs.ClaimedJob,
    action_id: uuid.UUID,
    admin: RunAdminPort,
    ref: ServiceRef,
    before: list[Any],
    after: list[Any],
    etag: str,
) -> None:
    """Steps 2-5, starting from an EXECUTING action."""
    try:
        snap = await admin.get_service(ref)
    except (RunAdminError, RunAdminTimeout) as exc:
        await _unknown(deps, job, action_id, f"get_service failed: {exc}")
        return
    if snap.etag != etag or split(snap.traffic) != split(before):
        await _finish(
            deps,
            job,
            action_id,
            ActionState.STALE,
            f"service changed since the proposal (etag {etag} -> {snap.etag}, "
            f"traffic {split(before)} -> {split(snap.traffic)})",
        )
        return
    targets = [
        TrafficTarget(revision=rev, percent=pct) for rev, pct in sorted(split(after).items())
    ]
    try:
        op = await admin.update_traffic(ref, targets, etag)
    except EtagMismatch as exc:
        await _finish(deps, job, action_id, ActionState.STALE, f"write rejected: {exc}")
        return
    except RunAdminTimeout as exc:
        await _unknown(deps, job, action_id, str(exc))
        return
    except RunAdminError as exc:
        await _finish(deps, job, action_id, ActionState.FAILED, f"update failed: {exc}")
        return

    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        a = await s.get(Action, action_id, with_for_update=True)
        assert a is not None
        a.provider_operation = op.name
        await audit(
            s,
            incident_id=a.incident_id,
            actor="executor",
            event_type="traffic_update_sent",
            now=deps.clock.now(),
            details={"action_id": str(a.id), "operation": op.name},
        )

    try:
        result = op if op.done else await admin.wait_operation(op.name, OPERATION_TIMEOUT_S)
    except (RunAdminTimeout, RunAdminError, TimeoutError) as exc:
        await _unknown(deps, job, action_id, f"waiting for {op.name}: {exc}")
        return
    if not result.done:
        await _unknown(deps, job, action_id, f"operation {op.name} still running after 120 s")
    elif result.error:
        await _finish(deps, job, action_id, ActionState.FAILED, f"operation failed: {result.error}")
    else:
        await _finish(deps, job, action_id, ActionState.APPLIED, None)


async def _finish(
    deps: ExecutorDeps,
    job: jobs.ClaimedJob,
    action_id: uuid.UUID,
    new: ActionState,
    error: str | None,
) -> None:
    now = deps.clock.now()
    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        loaded = await _load(s, action_id)
        assert loaded is not None
        a, inc = loaded.action, loaded.incident
        current = ActionState(a.state)
        if new is ActionState.APPLIED:
            await transition_action(
                s, a.id, expected=current, new=new, now=now, applied_at=now, error=None
            )
            await _start_verification(s, a, inc, now)
        elif new is ActionState.STALE:
            await _stale(s, a, inc, error or "service changed", now, current)
        else:
            await transition_action(s, a.id, expected=current, new=new, now=now, error=error)
            await _escalate(s, inc, f"rollback {new.value.lower()}: {error}", now)
            await audit(
                s,
                incident_id=inc.id,
                actor="executor",
                event_type=f"action_{new.value.lower()}",
                now=now,
                details={"action_id": str(a.id), "error": error},
            )
        await jobs.complete(s, job, now)
    log.info("execution_finished", state=new.value, error=error)


async def _start_verification(s: AsyncSession, a: Action, inc: Incident, now: datetime) -> None:
    if inc.state in (IncidentState.REMEDIATING.value, IncidentState.AWAITING_APPROVAL.value):
        await transition_incident(
            s, inc.id, expected=IncidentState(inc.state), new=IncidentState.VERIFYING, now=now
        )
    await jobs.enqueue(
        s,
        type="verify",
        aggregate_id=inc.id,
        dedup_key=verify_dedup_key(inc.id, a.id),
        payload={"action_id": str(a.id), "observe_from": now.isoformat()},
        now=now,
    )
    await audit(
        s,
        incident_id=inc.id,
        actor="executor",
        event_type="action_applied",
        now=now,
        details={
            "action_id": str(a.id),
            "change": describe_change(a.before_traffic, a.after_traffic),
            "operation": a.provider_operation,
        },
    )


async def _stale(
    s: AsyncSession, a: Action, inc: Incident, reason: str, now: datetime, current: ActionState
) -> None:
    await transition_action(s, a.id, expected=current, new=ActionState.STALE, now=now, error=reason)
    await _escalate(s, inc, f"rollback not applied: {reason}", now)
    await audit(
        s,
        incident_id=inc.id,
        actor="executor",
        event_type="action_stale",
        now=now,
        details={"action_id": str(a.id), "reason": reason},
    )


async def _escalate(s: AsyncSession, inc: Incident, reason: str, now: datetime) -> None:
    # A VERIFYING incident is the verifier's to settle (the alert closed meanwhile).
    if inc.state in (
        IncidentState.RESOLVED.value,
        IncidentState.ESCALATED.value,
        IncidentState.VERIFYING.value,
    ):
        return
    try:
        await transition_incident(
            s,
            inc.id,
            expected=IncidentState(inc.state),
            new=IncidentState.ESCALATED,
            now=now,
            escalation_reason=reason,
        )
    except Conflict:
        return


async def _escalate_unconfirmed(
    s: AsyncSession, action_id: uuid.UUID, now: datetime, error: str
) -> None:
    loaded = await _load(s, action_id)
    if loaded is None or loaded.incident.state != IncidentState.REMEDIATING.value:
        return
    minutes = int(ESCALATE_UNKNOWN_AFTER.total_seconds() // 60)
    await _escalate(
        s,
        loaded.incident,
        f"cannot confirm whether the rollback is live: Run Admin reads have failed for "
        f"{minutes}+ minutes ({error}). Check the service's traffic split by hand.",
        now,
    )
    await audit(
        s,
        incident_id=loaded.incident.id,
        actor="executor",
        event_type="action_unconfirmed",
        now=now,
        details={"action_id": str(action_id), "error": error},
    )


async def _recover_interruption(
    s: AsyncSession, job: jobs.ClaimedJob, action: Action, now: datetime
) -> bool:
    """Only the job that entered EXECUTING may recover its interrupted attempt.

    An unrelated sweep job can run while a retry is still talking to the provider.
    The execution audit event and the state transition commit together.
    """
    if action.state != ActionState.EXECUTING.value or job.attempts < 2:
        return False
    event = "execution_retried" if action.retried else "execution_started"
    owner = await s.scalar(
        select(AuditEvent.correlation_id)
        .where(
            AuditEvent.incident_id == action.incident_id,
            AuditEvent.event_type == event,
            AuditEvent.details["action_id"].as_string() == str(action.id),
        )
        .order_by(AuditEvent.seq.desc())
        .limit(1)
    )
    if owner != str(job.id):
        return False
    await _queue_reconciliation(s, job, action, now, "previous execution attempt interrupted")
    return True


async def _queue_reconciliation(
    s: AsyncSession, job: jobs.ClaimedJob, a: Action, now: datetime, why: str
) -> None:
    await transition_action(
        s, a.id, expected=ActionState.EXECUTING, new=ActionState.UNKNOWN, now=now, error=why
    )
    n = 2 if a.retried else 1
    await jobs.enqueue(
        s,
        type="reconcile",
        aggregate_id=a.incident_id,
        dedup_key=reconcile_dedup_key(a.id, n),
        payload={"action_id": str(a.id)},
        run_at=now + RECONCILE_AFTER,
        now=now,
    )
    await audit(
        s,
        incident_id=a.incident_id,
        actor="executor",
        event_type="action_unknown",
        now=now,
        details={"action_id": str(a.id), "reason": why},
    )
    await jobs.complete(s, job, now)


async def _unknown(
    deps: ExecutorDeps, job: jobs.ClaimedJob, action_id: uuid.UUID, why: str
) -> None:
    now = deps.clock.now()
    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        a = await s.get(Action, action_id, with_for_update=True)
        assert a is not None
        await _queue_reconciliation(s, job, a, now, why)
    log.warning("execution_unknown", reason=why)


# ----------------------------------------------------------------- reconcile


async def run_reconcile(deps: ExecutorDeps, job: jobs.ClaimedJob) -> None:
    action_id = uuid.UUID(job.payload["action_id"])
    bind_context(action_id=action_id, job_id=job.id)
    now = deps.clock.now()
    async with transaction(deps.sessions) as s:
        await jobs.fence(s, job)
        loaded = await _load(s, action_id)
        if loaded and await _recover_interruption(s, job, loaded.action, now):
            return
        if loaded is None or loaded.action.state != ActionState.UNKNOWN.value:
            await jobs.complete(s, job, now)
            return
        a = loaded.action
        before, after, etag = a.before_traffic, a.after_traffic, a.service_etag
        op_name, retried = a.provider_operation, a.retried
        unknown_since, escalated = a.updated_at, loaded.incident.state == "ESCALATED"
        admin = deps.run_admin(loaded.incident, loaded.service)
        ref = loaded.ref

    op: Operation | None = None
    try:
        snap: ServiceSnapshot = await admin.get_service(ref)
    except (RunAdminError, RunAdminTimeout) as exc:
        # Still can't tell. Leave it UNKNOWN; the sweep tries again. Past the limit, a
        # human is told once; reconciling continues only to record what happened.
        now = deps.clock.now()
        async with transaction(deps.sessions) as s:
            await jobs.fence(s, job)
            if now - unknown_since >= ESCALATE_UNKNOWN_AFTER:
                await _escalate_unconfirmed(s, action_id, now, str(exc))
            await jobs.complete(s, job, now)
        log.warning("reconcile_read_failed", error=str(exc))
        return

    if op_name:
        # The operation is secondary evidence: Cloud Run garbage-collects them, and a
        # lookup that fails must not hide what the live split already shows.
        try:
            op = await admin.get_operation(op_name)
        except (RunAdminError, RunAdminTimeout) as exc:
            log.warning("reconcile_operation_unavailable", operation=op_name, error=str(exc))

    now_split = split(snap.traffic)
    if op is not None and not op.done:
        # The operation can still change the split. Neither retry nor mark it stale.
        now = deps.clock.now()
        async with transaction(deps.sessions) as s:
            await jobs.reschedule(s, job, now, now + RECONCILE_AFTER)
        return
    if now_split == split(after):
        # The approved split is live; verification decides whether it worked.
        await _finish(deps, job, action_id, ActionState.APPLIED, None)
    elif op is not None and op.error:
        await _finish(deps, job, action_id, ActionState.FAILED, f"operation failed: {op.error}")
    elif now_split == split(before) and escalated:
        # Never write once a human has been handed the incident.
        await _finish(
            deps,
            job,
            action_id,
            ActionState.FAILED,
            "not applied, and not retried: the incident was escalated while unconfirmed",
        )
    elif now_split == split(before) and snap.etag == etag and not retried:
        async with transaction(deps.sessions) as s:
            await jobs.fence(s, job)
            await transition_action(
                s,
                action_id,
                expected=ActionState.UNKNOWN,
                new=ActionState.EXECUTING,
                now=deps.clock.now(),
                retried=True,
            )
            await audit(
                s,
                incident_id=loaded.incident.id,
                actor="executor",
                event_type="execution_retried",
                correlation_id=str(job.id),
                now=deps.clock.now(),
                details={"action_id": str(action_id), "reason": "traffic unchanged, same etag"},
            )
        await _apply(deps, job, action_id, admin, ref, before, after, etag)
    else:
        await _finish(
            deps,
            job,
            action_id,
            ActionState.STALE,
            f"after an unknown outcome the service shows {now_split} (etag {snap.etag}), "
            "neither the proposal's before nor after",
        )
