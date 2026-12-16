"""GCP adapters against mocked clients: no network, no credentials."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from google.api_core import exceptions as gexc
from google.cloud import run_v2
from google.cloud.logging_v2.types import LogEntry
from google.cloud.monitoring_v3 import TimeSeries
from google.longrunning import operations_pb2
from google.rpc import status_pb2

from rr_domain.ports import (
    EtagMismatch,
    ProbeResult,
    RunAdminError,
    RunAdminTimeout,
    ServiceRef,
    TelemetryError,
)
from rr_domain.schemas import TrafficTarget
from rr_telemetry.gcp import GcpTelemetry
from rr_telemetry.logs import GcpErrorGroups, fingerprint
from rr_telemetry.monitoring import GcpMetrics
from rr_telemetry.probes import (
    CheckoutProbe,
    GcpProbeResults,
    probe_log_record,
    tag_url,
)
from rr_telemetry.run_admin import GcpRunAdmin

SVC = ServiceRef("proj", "us-central1", "prod", "checkout")
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
M1 = T0 + timedelta(minutes=1)
M2 = T0 + timedelta(minutes=2)


async def agen(items: list[Any]) -> AsyncIterator[Any]:
    for item in items:
        yield item


# ------------------------------------------------------------------ metrics


def counter_series(revision: str, status_class: str, counts: dict[datetime, int]) -> TimeSeries:
    return TimeSeries(
        metric={"labels": {"revision": revision, "status_class": status_class}},
        resource={"type": "cloud_run_revision", "labels": {"service_name": "checkout"}},
        points=[
            {"interval": {"end_time": at}, "value": {"int64_value": n}} for at, n in counts.items()
        ],
    )


def latency_series(revision: str, values: dict[datetime, float]) -> TimeSeries:
    return TimeSeries(
        resource={"type": "cloud_run_revision", "labels": {"revision_name": revision}},
        points=[
            {"interval": {"end_time": at}, "value": {"double_value": v}} for at, v in values.items()
        ],
    )


def metric_client(counters: list[TimeSeries], latencies: list[TimeSeries] | Exception) -> Any:
    async def list_time_series(request: Any) -> AsyncIterator[Any]:
        if "request_latencies" in request.filter:
            if isinstance(latencies, Exception):
                raise latencies
            return agen(latencies)
        return agen(counters)

    client = MagicMock()
    client.list_time_series = AsyncMock(side_effect=list_time_series)
    return client


async def test_series_sums_status_classes_per_minute() -> None:
    client = metric_client(
        [
            counter_series("r1", "2xx", {M1: 90, M2: 80}),
            counter_series("r1", "5xx", {M1: 10, M2: 20}),
            counter_series("r2", "2xx", {M1: 0}),
        ],
        [latency_series("r1", {M1: 250.0})],
    )
    series = await GcpMetrics(client).request_series(SVC, T0, T0 + timedelta(minutes=3))
    assert [s.revision for s in series] == ["r1", "r2"]
    r1 = series[0].points
    assert [(p.requests, p.errors_5xx) for p in r1] == [(100, 10), (100, 20)]
    assert (r1[0].start, r1[0].end) == (T0, M1)
    assert [p.latency_p95_ms for p in r1] == [250.0, None]
    assert series[1].points[0].requests == 0  # zero-request minute still yields a point

    request = client.list_time_series.call_args_list[0].kwargs["request"]
    assert request.name == "projects/proj"
    assert 'resource.labels.service_name="checkout"' in request.filter
    assert 'resource.labels.location="us-central1"' in request.filter


async def test_latency_failure_degrades_but_count_failure_raises() -> None:
    counters = [counter_series("r1", "2xx", {M1: 5})]
    degraded = metric_client(counters, gexc.InternalServerError("boom"))
    series = await GcpMetrics(degraded).request_series(SVC, T0, M2)
    assert series[0].points[0].latency_p95_ms is None

    client = MagicMock()
    client.list_time_series = AsyncMock(side_effect=gexc.PermissionDenied("nope"))
    with pytest.raises(TelemetryError, match="PermissionDenied"):
        await GcpMetrics(client).request_series(SVC, T0, M2)


async def test_deadline_exceeded_is_a_telemetry_error() -> None:
    client = MagicMock()
    client.list_time_series = AsyncMock(side_effect=gexc.DeadlineExceeded("slow"))
    with pytest.raises(TelemetryError, match="timed out"):
        await GcpMetrics(client).request_series(SVC, T0, M2)


# ------------------------------------------------------------------ logs


def test_fingerprint_normalises_numbers_and_ids() -> None:
    a = fingerprint("payment 4821 failed for order 9f8b7c6d5e4f after 31.5ms\nstack...")
    b = fingerprint("payment 17 failed for order 0a1b2c3d4e5f after 2ms")
    assert a == b == "payment <n> failed for order <n> after <n>ms"
    assert fingerprint("id 123e4567-e89b-12d3-a456-426614174000 at 0xdeadBEEF") == "id <n> at <n>"
    assert fingerprint("connection refused") == "connection refused"
    assert fingerprint("") == ""


def log_entry(at: datetime, revision: str, **kwargs: Any) -> LogEntry:
    return LogEntry(
        timestamp=at,
        resource={"type": "cloud_run_revision", "labels": {"revision_name": revision}},
        **kwargs,
    )


async def test_error_groups_order_and_fields() -> None:
    entries = [
        log_entry(M1, "r2", json_payload={"error": "db timeout after 30s", "message": "x"}),
        log_entry(M2, "r2", json_payload={"error": "db timeout after 45s"}),
        log_entry(T0, "r2", json_payload={"error": "db timeout after 5s"}),
        log_entry(M1, "r2", text_payload="boom 1\nTraceback..."),
        log_entry(M2, "r1", json_payload={"message": "boom 2"}),
        log_entry(M1, "r1", json_payload={"message": "boom 9"}),
    ]
    client = MagicMock()
    client.list_log_entries = AsyncMock(return_value=agen(entries))
    groups = await GcpErrorGroups(client).error_groups(SVC, T0, M2, None)
    assert [(g.fingerprint, g.revision, g.count) for g in groups] == [
        ("db timeout after <n>s", "r2", 3),
        ("boom <n>", "r1", 2),
        ("boom <n>", "r2", 1),
    ]
    assert groups[0].first_seen == T0
    assert groups[0].example == "db timeout after 30s"
    request = client.list_log_entries.call_args.kwargs["request"]
    assert request.resource_names == ["projects/proj"]
    assert "severity>=ERROR" in request.filter
    assert "revision_name" not in request.filter


async def test_error_groups_revision_filter_and_cap() -> None:
    long = "x" * 500
    client = MagicMock()
    client.list_log_entries = AsyncMock(
        return_value=agen([log_entry(M1, "r1", json_payload={"error": long})] * 1500)
    )
    groups = await GcpErrorGroups(client).error_groups(SVC, T0, M2, "r1")
    assert groups[0].count == 1000
    assert len(groups[0].example) == 300
    assert (
        'resource.labels.revision_name="r1"'
        in client.list_log_entries.call_args.kwargs["request"].filter
    )


async def test_error_groups_wraps_api_errors() -> None:
    client = MagicMock()
    client.list_log_entries = AsyncMock(side_effect=gexc.ResourceExhausted("quota"))
    with pytest.raises(TelemetryError, match="ResourceExhausted"):
        await GcpErrorGroups(client).error_groups(SVC, T0, M2, None)


# ------------------------------------------------------------------ run admin

SECRET_VALUE = "super-secret-plaintext"
PLAIN_VALUE = "plain-env-value"


def make_revision(name: str, created: datetime, *, secret_version: str = "3") -> Any:
    return run_v2.Revision(
        name=f"projects/proj/locations/us-central1/services/checkout/revisions/{name}",
        create_time=created,
        labels={"commit": "abc"},
        containers=[
            run_v2.Container(
                image="us-docker.pkg.dev/proj/checkout@sha256:aa",
                env=[
                    run_v2.EnvVar(name="PAYMENTS_URL", value=PLAIN_VALUE),
                    run_v2.EnvVar(
                        name="API_KEY",
                        value_source=run_v2.EnvVarSource(
                            secret_key_ref=run_v2.SecretKeySelector(
                                secret="api-key", version=secret_version
                            )
                        ),
                    ),
                ],
            )
        ],
    )


def make_service(etag: str = "etag-1") -> Any:
    prefix = "projects/proj/locations/us-central1/services/checkout"
    return run_v2.Service(
        name=prefix,
        etag=etag,
        generation=7,
        update_time=M1,
        latest_ready_revision=f"{prefix}/revisions/checkout-00002",
        traffic_statuses=[
            run_v2.TrafficTargetStatus(
                type_=run_v2.TrafficTargetAllocationType.TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION,
                revision="checkout-00001",
                percent=90,
            ),
            run_v2.TrafficTargetStatus(
                type_=run_v2.TrafficTargetAllocationType.TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST,
                percent=10,
            ),
        ],
    )


def admin(service: Any | None = None, **kwargs: Any) -> tuple[GcpRunAdmin, Any, Any]:
    services = MagicMock()
    services.get_service = AsyncMock(return_value=service or make_service())
    revisions = MagicMock()
    revisions.list_revisions = AsyncMock(
        return_value=agen(
            [
                make_revision("checkout-00002", M1, secret_version="4"),
                make_revision("checkout-00001", T0),
            ]
        )
    )
    return GcpRunAdmin(services, revisions, **kwargs), services, revisions


async def test_revision_history_mapping_and_no_secret_leak() -> None:
    gcp, _, _ = admin()
    history = await gcp.revision_history(SVC, T0 - timedelta(hours=1), M2)
    assert [r.name for r in history.revisions] == ["checkout-00001", "checkout-00002"]
    first, second = history.revisions
    assert first.image == "us-docker.pkg.dev/proj/checkout@sha256:aa"
    assert first.labels == {"commit": "abc"}
    assert first.created_at == T0
    assert len(first.env_fingerprint) == 12
    assert first.env_fingerprint != second.env_fingerprint  # secret version differs
    assert PLAIN_VALUE not in history.model_dump_json()
    assert "api-key" not in history.model_dump_json()
    assert {(t.revision, t.percent) for t in history.current_traffic} == {
        ("checkout-00001", 90),
        ("checkout-00002", 10),
    }
    assert len(history.traffic_changes) == 1
    assert history.traffic_changes[0].at == M1
    assert history.etag == "etag-1"


async def test_revision_history_excludes_revisions_after_until() -> None:
    gcp, _, _ = admin()
    history = await gcp.revision_history(SVC, T0, T0 + timedelta(seconds=30))
    assert [r.name for r in history.revisions] == ["checkout-00001"]


async def test_revision_history_error_is_telemetry_error() -> None:
    gcp, services, _ = admin()
    services.get_service.side_effect = gexc.ServiceUnavailable("down")
    with pytest.raises(TelemetryError):
        await gcp.revision_history(SVC, T0, M2)


async def test_get_service_snapshot() -> None:
    gcp, _, _ = admin()
    snap = await gcp.get_service(SVC)
    assert (snap.name, snap.etag, snap.generation) == ("checkout", "etag-1", 7)
    assert len(snap.revisions) == 2


async def test_update_traffic_writes_with_matching_etag() -> None:
    gcp, services, _ = admin()
    services.update_service = AsyncMock(return_value=MagicMock(operation=MagicMock()))
    services.update_service.return_value.operation.name = "projects/proj/locations/x/operations/op1"
    op = await gcp.update_traffic(
        SVC, [TrafficTarget(revision="checkout-00001", percent=100)], "etag-1"
    )
    assert (op.name, op.done) == ("projects/proj/locations/x/operations/op1", False)
    sent = services.update_service.call_args.kwargs["request"].service
    assert sent.etag == "etag-1"
    assert [(t.revision, t.percent) for t in sent.traffic] == [("checkout-00001", 100)]
    assert sent.traffic[0].type_ == (
        run_v2.TrafficTargetAllocationType.TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION
    )


async def test_update_traffic_etag_mismatch_makes_no_write() -> None:
    gcp, services, _ = admin(make_service("etag-2"))
    services.update_service = AsyncMock()
    with pytest.raises(EtagMismatch):
        await gcp.update_traffic(SVC, [TrafficTarget(revision="a", percent=100)], "etag-1")
    services.update_service.assert_not_called()


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (gexc.Aborted("etag"), EtagMismatch),
        (gexc.FailedPrecondition("etag"), EtagMismatch),
        (gexc.DeadlineExceeded("slow"), RunAdminTimeout),
        (gexc.ServiceUnavailable("down"), RunAdminTimeout),
        (gexc.InternalServerError("ambiguous"), RunAdminTimeout),
        (gexc.BadGateway("ambiguous"), RunAdminTimeout),
        (ConnectionResetError("response lost"), RunAdminTimeout),
        (TimeoutError(), RunAdminTimeout),
        (gexc.PermissionDenied("no"), RunAdminError),
        (gexc.NotFound("gone"), RunAdminError),
    ],
)
async def test_update_traffic_error_mapping(raised: Exception, expected: type[Exception]) -> None:
    gcp, services, _ = admin()
    services.update_service = AsyncMock(side_effect=raised)
    with pytest.raises(expected) as info:
        await gcp.update_traffic(SVC, [TrafficTarget(revision="a", percent=100)], "etag-1")
    assert type(info.value) is expected


async def test_get_operation_maps_done_and_error() -> None:
    gcp, services, _ = admin()
    services.get_operation = AsyncMock(
        return_value=operations_pb2.Operation(
            name="op1", done=True, error=status_pb2.Status(code=9, message="bad traffic")
        )
    )
    op = await gcp.get_operation("op1")
    assert (op.name, op.done, op.error) == ("op1", True, "bad traffic")
    assert services.get_operation.call_args.kwargs["request"] == {"name": "op1"}


async def test_wait_operation_polls_until_done() -> None:
    gcp, services, _ = admin(poll_interval_s=0.001)
    services.get_operation = AsyncMock(
        side_effect=[
            operations_pb2.Operation(name="op1", done=False),
            operations_pb2.Operation(name="op1", done=False),
            operations_pb2.Operation(name="op1", done=True),
        ]
    )
    op = await gcp.wait_operation("op1", 5)
    assert op.done and op.error is None
    assert services.get_operation.await_count == 3


async def test_wait_operation_times_out() -> None:
    gcp, services, _ = admin(poll_interval_s=0.01)
    services.get_operation = AsyncMock(return_value=operations_pb2.Operation(name="op1"))
    with pytest.raises(RunAdminTimeout):
        await gcp.wait_operation("op1", 0.05)


# ------------------------------------------------------------------ probes


def test_tag_url() -> None:
    assert (
        tag_url("https://checkout-abc123-uc.a.run.app", "r2")
        == "https://r2---checkout-abc123-uc.a.run.app"
    )
    with pytest.raises(ValueError):
        tag_url("http://insecure", "r2")


def probe(handler: Callable[[httpx.Request], httpx.Response]) -> CheckoutProbe:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return CheckoutProbe(lambda rev: tag_url("https://checkout-abc-uc.a.run.app", rev), http)


async def test_probe_success_sends_test_order() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"order_id": "o-1"})

    result = await probe(handler).run_once("r2")
    assert result.passed and result.order_id == "o-1" and result.status_code == 200
    assert result.revision == "r2"
    assert str(seen[0].url) == "https://r2---checkout-abc-uc.a.run.app/checkout"
    body = json.loads(seen[0].content)
    assert body["test_order"] is True
    assert body["items"] == [{"sku": "probe-sku", "qty": 1, "price_cents": 100}]


@pytest.mark.parametrize(
    ("response", "status", "detail"),
    [
        (httpx.Response(500, json={"error": "x"}), 500, "unexpected status 500"),
        (httpx.Response(200, json={"ok": True}), 200, "200 without order_id"),
        (httpx.Response(200, text="not json"), 200, "200 without order_id"),
    ],
)
async def test_probe_failures(response: httpx.Response, status: int, detail: str) -> None:
    result = await probe(lambda _: response).run_once("r2")
    assert not result.passed and result.status_code == status and result.detail == detail
    assert result.order_id is None


async def test_probe_transport_error_fails_without_raising() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    result = await probe(handler).run_once(None)
    assert not result.passed and result.status_code is None
    assert "ConnectTimeout" in result.detail


async def test_probe_results_read_back_from_logs() -> None:
    ok = ProbeResult(at=M1, revision="r2", passed=True, status_code=200, order_id="o-1")
    bad = ProbeResult(at=M2, revision="r2", passed=False, status_code=500, detail="boom")
    entries = [LogEntry(timestamp=r.at, json_payload=probe_log_record(r)) for r in (bad, ok)]
    client = MagicMock()
    client.list_log_entries = AsyncMock(return_value=agen(entries))
    results = await GcpProbeResults(client).probe_results(SVC, T0, T0 + timedelta(minutes=5), "r2")
    assert [(r.at, r.passed, r.status_code, r.order_id, r.detail) for r in results] == [
        (M1, True, 200, "o-1", ""),
        (M2, False, 500, None, "boom"),
    ]
    flt = client.list_log_entries.call_args.kwargs["request"].filter
    assert 'jsonPayload.message="probe_result"' in flt
    assert 'jsonPayload.revision="r2"' in flt


# ------------------------------------------------------------------ composition


def test_gcp_telemetry_needs_no_credentials() -> None:
    GcpTelemetry()  # must not build any Google client


async def test_gcp_telemetry_timeout_is_telemetry_error() -> None:
    class Slow(GcpMetrics):
        async def request_series(self, *args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(1)

    tel = GcpTelemetry(timeout_s=0.01, metrics=Slow())
    with pytest.raises(TelemetryError, match="timed out"):
        await tel.request_series(SVC, T0, M2)


async def test_gcp_telemetry_delegates() -> None:
    client = metric_client([counter_series("r1", "2xx", {M1: 3})], [])
    tel = GcpTelemetry(metrics=GcpMetrics(client))
    series = await tel.request_series(SVC, T0, M2)
    assert series[0].points[0].requests == 3


# EC-EXE-010: the executor only has defined paths for the port's own errors. A raw
# transport or decoding error must arrive as one of them, never as itself.
@pytest.mark.parametrize(
    "raised", [OSError(113, "No route to host"), ValueError("bad payload"), KeyError("traffic")]
)
async def test_raw_errors_on_reads_become_run_admin_errors(raised: Exception) -> None:
    gcp, services, _ = admin()
    services.get_service = AsyncMock(side_effect=raised)
    services.get_operation = AsyncMock(side_effect=raised)
    with pytest.raises(RunAdminError):
        await gcp.get_service(SVC)
    with pytest.raises(RunAdminError):
        await gcp.get_operation("op1")


@pytest.mark.parametrize("raised", [OSError(113, "No route to host"), ValueError("bad response")])
async def test_raw_errors_on_the_write_mean_effect_unknown(raised: Exception) -> None:
    gcp, services, _ = admin()
    services.update_service = AsyncMock(side_effect=raised)
    with pytest.raises(RunAdminTimeout):
        await gcp.update_traffic(SVC, [TrafficTarget(revision="a", percent=100)], "etag-1")


async def test_a_malformed_write_response_means_effect_unknown() -> None:
    gcp, services, _ = admin()
    services.update_service = AsyncMock(return_value=object())  # no .operation
    with pytest.raises(RunAdminTimeout):
        await gcp.update_traffic(SVC, [TrafficTarget(revision="a", percent=100)], "etag-1")
