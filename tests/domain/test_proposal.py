from datetime import UTC, datetime

from rr_domain.proposal import build_proposal, describe_change, rollback_traffic
from rr_domain.schemas import TrafficTarget

T = datetime(2026, 12, 1, 12, 15, tzinfo=UTC)
BEFORE = [TrafficTarget(revision="v42", percent=50), TrafficTarget(revision="v41", percent=50)]


def _p(**kw: object):  # type: ignore[no-untyped-def]
    args: dict[str, object] = dict(
        service="projects/p/locations/r/services/checkout",
        investigation_id="i-1",
        current_traffic=BEFORE,
        etag="e1",
        target_revision="v41",
        evidence_ids=["ev-b-1", "ev-a-2"],
        policy_version="v1",
        expires_at=T,
    )
    args.update(kw)
    return build_proposal(**args)  # type: ignore[arg-type]


def test_rollback_sends_everything_to_the_target() -> None:
    after = rollback_traffic([TrafficTarget(revision="v42", percent=100)], "v41")
    assert after == [
        TrafficTarget(revision="v41", percent=100),
        TrafficTarget(revision="v42", percent=0),
    ]


def test_hash_is_stable_and_order_independent() -> None:
    a = _p()
    b = _p(current_traffic=list(reversed(BEFORE)), evidence_ids=["ev-a-2", "ev-b-1", "ev-a-2"])
    assert a.hash() == b.hash()
    assert len(a.hash()) == 64


def test_hash_changes_with_anything_the_operator_approves() -> None:
    base = _p().hash()
    for change in (
        {"etag": "e2"},
        {"target_revision": "v40"},
        {"evidence_ids": ["ev-a-2"]},
        {"policy_version": "v2"},
        {"investigation_id": "i-2"},
        {"current_traffic": [TrafficTarget(revision="v42", percent=100)]},
    ):
        assert _p(**change).hash() != base, change


def test_expiry_is_not_part_of_the_hash() -> None:
    assert _p().hash() == _p(expires_at=datetime(2030, 1, 1, tzinfo=UTC)).hash()


def test_describe_change() -> None:
    p = _p()
    assert describe_change(p.before_traffic, p.after_traffic) == "v41: 50% -> 100%, v42: 50% -> 0%"
