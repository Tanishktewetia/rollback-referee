from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from rr_domain.ports import EtagMismatch, FakeClock, RunAdminTimeout, ServiceRef
from rr_domain.schemas import TrafficTarget
from rr_telemetry.fake_run_admin import FakeRunAdmin
from rr_telemetry.fixtures import load_bundle

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SVC = ServiceRef("p", "r", "staging", "checkout")


def _fake(name: str, tmp: Path | None = None) -> tuple[FakeRunAdmin, FakeClock]:
    clock = FakeClock(T0 + timedelta(minutes=5))
    fake = FakeRunAdmin(clock, tmp)
    fake.seed_from_bundle(SVC, load_bundle("fixtures", name), T0)
    return fake, clock


async def test_seeded_from_the_bundle_and_etag_guarded() -> None:
    fake, _ = _fake("revision_regression_01")
    snap = await fake.get_service(SVC)
    etag = load_bundle("fixtures", "revision_regression_01").spec.etag
    assert snap.etag == etag
    assert {t.revision: t.percent for t in snap.traffic} == {
        "checkout-00041-kel": 50,
        "checkout-00042-vop": 50,
    }
    with pytest.raises(EtagMismatch):
        await fake.update_traffic(
            SVC, [TrafficTarget(revision="checkout-00041-kel", percent=100)], "old"
        )
    assert (await fake.get_service(SVC)).etag == etag  # nothing changed
    op = await fake.update_traffic(
        SVC, [TrafficTarget(revision="checkout-00041-kel", percent=100)], etag
    )
    assert op.done and (await fake.get_operation(op.name)).error is None
    after = await fake.get_service(SVC)
    assert after.etag != etag and after.generation == snap.generation + 1


async def test_unknown_revision_is_rejected() -> None:
    fake, _ = _fake("revision_regression_01")
    with pytest.raises(EtagMismatch, match="unknown revisions"):
        etag = (await fake.get_service(SVC)).etag
        await fake.update_traffic(SVC, [TrafficTarget(revision="nope", percent=100)], etag)


async def test_concurrent_deploy_lands_on_time() -> None:
    fake, clock = _fake("concurrent_change_01")
    before = await fake.get_service(SVC)
    clock.advance(minutes=3)
    snap = await fake.get_service(SVC)
    assert snap.etag != before.etag
    assert len(snap.revisions) == 3


async def test_injected_timeout_applies_then_raises_once() -> None:
    fake, _ = _fake("concurrent_change_05")
    snap = await fake.get_service(SVC)
    target = [t for t in snap.revisions if t.name not in {x.revision for x in snap.traffic}]
    rev = snap.traffic[0].revision if not target else target[0].name
    with pytest.raises(RunAdminTimeout):
        await fake.update_traffic(SVC, [TrafficTarget(revision=rev, percent=100)], snap.etag)
    assert {t.revision for t in (await fake.get_service(SVC)).traffic} == {rev}


async def test_state_survives_a_restart(tmp_path: Path) -> None:
    state = tmp_path / "fake.json"
    fake, clock = _fake("concurrent_change_01", state)
    snap = await fake.get_service(SVC)
    again = FakeRunAdmin(clock, state)
    assert (await again.get_service(SVC)).etag == snap.etag
    clock.advance(minutes=3)
    assert (await again.get_service(SVC)).etag != snap.etag  # the scheduled deploy survived
