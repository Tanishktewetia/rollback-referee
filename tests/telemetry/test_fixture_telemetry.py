from datetime import UTC, datetime, timedelta

import pytest

from rr_domain.features import compute_features
from rr_domain.ports import ServiceRef, TelemetryError
from rr_telemetry.fixtures import FixtureTelemetry, list_bundles, load_bundle

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SVC = ServiceRef("rr-staging", "us-central1", "staging", "checkout")


async def _features(name: str, minutes_after: int = 5):
    bundle = load_bundle("fixtures", name)
    tel = FixtureTelemetry(bundle, T0)
    cutoff = T0 + timedelta(minutes=minutes_after - 3)
    series = await tel.request_series(SVC, T0 - timedelta(minutes=60), cutoff)
    history = await tel.revision_history(SVC, T0 - timedelta(hours=24), cutoff)
    return compute_features(t0=T0, cutoff=cutoff, series=series, history=history)


def test_every_bundle_parses() -> None:
    names = list_bundles("fixtures")
    assert "revision_regression_01" in names
    for name in names:
        bundle = load_bundle("fixtures", name)
        assert bundle.expected is not None, name


def test_unknown_bundle_is_refused() -> None:
    with pytest.raises(FileNotFoundError):
        load_bundle("fixtures", "../etc")


async def test_expansion_is_deterministic() -> None:
    bundle = load_bundle("fixtures", "revision_regression_01")
    a = await FixtureTelemetry(bundle, T0).request_series(SVC, T0 - timedelta(hours=1), T0)
    b = await FixtureTelemetry(bundle, T0).request_series(SVC, T0 - timedelta(hours=1), T0)
    assert a == b


async def test_demo_a_features_point_at_the_new_revision() -> None:
    f = await _features("revision_regression_01")
    assert f.newest_revision == "checkout-00042-vop"
    assert f.previous_revision == "checkout-00041-kel"
    assert f.first_bad_minute == T0 - timedelta(minutes=12)
    ratio = f.newest_vs_previous_ratio()
    assert ratio is not None and ratio > 5
    assert (f.rate("checkout-00041-kel", "incident") or 0) < 0.01
    assert not f.spike_on_all_revisions
    assert f.minutes_from_shift_to_first_bad == 0
    assert f.telemetry_complete


async def test_demo_b_features_show_a_shared_cause() -> None:
    f = await _features("shared_dependency_01")
    assert f.spike_on_all_revisions
    assert f.shared_spike_revisions == ["checkout-00042-vop", "checkout-00043-ruz"]
    ratio = f.newest_vs_previous_ratio()
    assert ratio is not None and ratio < 2


async def test_post_change_series_starts_at_applied_time() -> None:
    bundle = load_bundle("fixtures", "revision_regression_01")
    applied = T0 + timedelta(minutes=10)
    tel = FixtureTelemetry(bundle, T0, applied_at=applied)
    series = await tel.request_series(SVC, applied, applied + timedelta(minutes=5))
    assert [s.revision for s in series] == ["checkout-00041-kel"]
    assert len(series[0].points) == 5
    probes = await tel.probe_results(SVC, applied, applied + timedelta(minutes=3), None)
    assert probes and all(p.passed for p in probes)


async def test_injected_failures_raise_telemetry_error() -> None:
    bundle = load_bundle("fixtures", "revision_regression_01")
    bundle.spec.failures.error_groups = True
    with pytest.raises(TelemetryError):
        await FixtureTelemetry(bundle, T0).error_groups(SVC, T0, T0, None)
