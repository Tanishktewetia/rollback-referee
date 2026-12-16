"""Incident and action state machines and their allowed transitions.

The incident and the action have separate machines on purpose: a service can recover
before anyone approves, and a rollback can be applied while checkout still fails.
Every transition is persisted as a compare-and-set UPDATE (``WHERE state = :expected
AND version = :v``); these tables only say which moves are legal.
"""

from __future__ import annotations

from enum import StrEnum


class IncidentState(StrEnum):
    OPEN = "OPEN"
    INVESTIGATING = "INVESTIGATING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    REMEDIATING = "REMEDIATING"
    VERIFYING = "VERIFYING"
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"


class ActionState(StrEnum):
    PROPOSED = "PROPOSED"
    APPROVED = "APPROVED"
    EXECUTING = "EXECUTING"
    APPLIED = "APPLIED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    STALE = "STALE"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


TERMINAL_INCIDENT_STATES: frozenset[IncidentState] = frozenset({IncidentState.RESOLVED})

NON_TERMINAL_INCIDENT_STATES: frozenset[IncidentState] = frozenset(
    s for s in IncidentState if s not in TERMINAL_INCIDENT_STATES
)

INCIDENT_TRANSITIONS: dict[IncidentState, frozenset[IncidentState]] = {
    # ESCALATED: an investigation that keeps failing before it can start must still
    # reach a human (the runner escalates permanently failed jobs).
    IncidentState.OPEN: frozenset(
        {IncidentState.INVESTIGATING, IncidentState.VERIFYING, IncidentState.ESCALATED}
    ),
    IncidentState.INVESTIGATING: frozenset(
        {IncidentState.AWAITING_APPROVAL, IncidentState.ESCALATED, IncidentState.VERIFYING}
    ),
    IncidentState.AWAITING_APPROVAL: frozenset(
        {IncidentState.REMEDIATING, IncidentState.ESCALATED, IncidentState.VERIFYING}
    ),
    IncidentState.REMEDIATING: frozenset({IncidentState.VERIFYING, IncidentState.ESCALATED}),
    IncidentState.VERIFYING: frozenset({IncidentState.RESOLVED, IncidentState.ESCALATED}),
    IncidentState.ESCALATED: frozenset({IncidentState.INVESTIGATING, IncidentState.VERIFYING}),
    IncidentState.RESOLVED: frozenset(),
}

TERMINAL_ACTION_STATES: frozenset[ActionState] = frozenset(
    {
        ActionState.APPLIED,
        ActionState.REJECTED,
        ActionState.EXPIRED,
        ActionState.STALE,
        ActionState.FAILED,
    }
)

# Actions in these states hold the per-service execution lock (a partial unique index).
LOCKING_ACTION_STATES: frozenset[ActionState] = frozenset(
    {ActionState.APPROVED, ActionState.EXECUTING, ActionState.UNKNOWN}
)

ACTION_TRANSITIONS: dict[ActionState, frozenset[ActionState]] = {
    ActionState.PROPOSED: frozenset(
        {ActionState.APPROVED, ActionState.REJECTED, ActionState.EXPIRED, ActionState.STALE}
    ),
    ActionState.APPROVED: frozenset({ActionState.EXECUTING, ActionState.STALE}),
    ActionState.EXECUTING: frozenset(
        {ActionState.APPLIED, ActionState.STALE, ActionState.FAILED, ActionState.UNKNOWN}
    ),
    # UNKNOWN is resolved only by reconciliation; it may retry once (back to EXECUTING).
    ActionState.UNKNOWN: frozenset(
        {ActionState.APPLIED, ActionState.STALE, ActionState.FAILED, ActionState.EXECUTING}
    ),
    ActionState.APPLIED: frozenset(),
    ActionState.REJECTED: frozenset(),
    ActionState.EXPIRED: frozenset(),
    ActionState.STALE: frozenset(),
    ActionState.FAILED: frozenset(),
}


class IllegalTransition(ValueError):
    """Raised when code asks for a move the state machine does not allow."""


def check_incident_transition(src: IncidentState, dst: IncidentState) -> None:
    if dst not in INCIDENT_TRANSITIONS[src]:
        raise IllegalTransition(f"incident {src} -> {dst} is not allowed")


def check_action_transition(src: ActionState, dst: ActionState) -> None:
    if dst not in ACTION_TRANSITIONS[src]:
        raise IllegalTransition(f"action {src} -> {dst} is not allowed")
