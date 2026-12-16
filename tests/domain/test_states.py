import itertools

import pytest

from rr_domain.states import (
    ACTION_TRANSITIONS,
    INCIDENT_TRANSITIONS,
    LOCKING_ACTION_STATES,
    TERMINAL_ACTION_STATES,
    ActionState,
    IllegalTransition,
    IncidentState,
    check_action_transition,
    check_incident_transition,
)


def test_every_state_has_a_transition_entry() -> None:
    assert set(INCIDENT_TRANSITIONS) == set(IncidentState)
    assert set(ACTION_TRANSITIONS) == set(ActionState)


def test_resolved_is_terminal() -> None:
    assert INCIDENT_TRANSITIONS[IncidentState.RESOLVED] == frozenset()


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (IncidentState.OPEN, IncidentState.INVESTIGATING),
        (IncidentState.OPEN, IncidentState.ESCALATED),
        (IncidentState.INVESTIGATING, IncidentState.AWAITING_APPROVAL),
        (IncidentState.INVESTIGATING, IncidentState.ESCALATED),
        (IncidentState.AWAITING_APPROVAL, IncidentState.REMEDIATING),
        (IncidentState.AWAITING_APPROVAL, IncidentState.ESCALATED),
        (IncidentState.REMEDIATING, IncidentState.VERIFYING),
        (IncidentState.VERIFYING, IncidentState.RESOLVED),
        (IncidentState.VERIFYING, IncidentState.ESCALATED),
        (IncidentState.ESCALATED, IncidentState.INVESTIGATING),
    ],
)
def test_planned_incident_moves_are_legal(src: IncidentState, dst: IncidentState) -> None:
    check_incident_transition(src, dst)


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (IncidentState.OPEN, IncidentState.RESOLVED),
        (IncidentState.INVESTIGATING, IncidentState.RESOLVED),
        (IncidentState.AWAITING_APPROVAL, IncidentState.RESOLVED),
        (IncidentState.RESOLVED, IncidentState.OPEN),
        (IncidentState.ESCALATED, IncidentState.RESOLVED),
    ],
)
def test_nothing_resolves_without_verification(src: IncidentState, dst: IncidentState) -> None:
    with pytest.raises(IllegalTransition):
        check_incident_transition(src, dst)


def test_every_non_terminal_incident_can_reach_verifying() -> None:
    for state in IncidentState:
        if state not in (IncidentState.RESOLVED, IncidentState.VERIFYING):
            check_incident_transition(state, IncidentState.VERIFYING)


def test_action_happy_path() -> None:
    path = [
        ActionState.PROPOSED,
        ActionState.APPROVED,
        ActionState.EXECUTING,
        ActionState.APPLIED,
    ]
    for src, dst in itertools.pairwise(path):
        check_action_transition(src, dst)


def test_terminal_actions_have_no_exits() -> None:
    for state in TERMINAL_ACTION_STATES:
        assert ACTION_TRANSITIONS[state] == frozenset()


def test_unknown_must_be_reconciled_not_approved() -> None:
    with pytest.raises(IllegalTransition):
        check_action_transition(ActionState.UNKNOWN, ActionState.APPROVED)
    check_action_transition(ActionState.UNKNOWN, ActionState.APPLIED)


def test_locking_states_are_not_terminal() -> None:
    assert not LOCKING_ACTION_STATES & TERMINAL_ACTION_STATES
