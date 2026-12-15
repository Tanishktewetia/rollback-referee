"""Per-revision request series from Cloud Monitoring.

``GcpMetrics`` is the real counterpart of ``FixtureTelemetry.request_series``:

- request and 5xx counts come from the log-based counter
  ``logging.googleapis.com/user/checkout_requests`` (labels ``status_class`` and
  ``revision``), aligned to 60 s ``ALIGN_DELTA`` with no cross-series reducer, so every
  (revision, status_class) series is kept and summed here;
- p95 latency comes from ``run.googleapis.com/request_latencies`` (a DELTA distribution),
  aligned to 60 s and reduced with ``REDUCE_PERCENTILE_95`` grouped by revision, so the
  percentile is taken over the merged distribution rather than averaged across series.

Known limitations (none of this can be exercised without a GCP project):

- A latency query failure degrades to ``latency_p95_ms=None`` (logged) instead of failing
  the request counts. A request-count failure raises ``TelemetryError``.
- ``fresh`` is False when the window ends inside the assumed ingestion lag of a
  log-based metric (``ingestion_lag_s``, default 240 s, a conservative guess).
- Minutes with no reported series produce no point at all (not a zero point).
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from google.api_core import exceptions as gexc
from google.auth import exceptions as auth_exc
from google.cloud import monitoring_v3

from rr_domain.ports import Clock, ServiceRef, SystemClock, TelemetryError
from rr_domain.schemas import MetricPoint, RevisionSeries

log = logging.getLogger(__name__)

REQUESTS_METRIC = "logging.googleapis.com/user/checkout_requests"
LATENCY_METRIC = "run.googleapis.com/request_latencies"
ALIGNMENT = timedelta(seconds=60)


def quote(value: str) -> str:
    """Quote a value for a Cloud Monitoring / Cloud Logging filter string."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def to_utc(value: Any) -> datetime:
    """Convert a proto-plus timestamp (a datetime subclass with nanoseconds) to plain UTC."""
    return datetime.fromtimestamp(value.timestamp(), UTC)


def telemetry_error(what: str, exc: BaseException) -> TelemetryError:
    """Short, credential-free message for a failed Google call."""
    if isinstance(exc, TimeoutError | gexc.DeadlineExceeded | gexc.RetryError):
        return TelemetryError(f"{what}: timed out")
    if isinstance(exc, gexc.GoogleAPICallError):
        return TelemetryError(f"{what}: {type(exc).__name__} ({exc.code})")
    if isinstance(exc, auth_exc.GoogleAuthError):
        return TelemetryError(f"{what}: not authenticated")
    return TelemetryError(f"{what}: {type(exc).__name__}")


GOOGLE_ERRORS = (gexc.GoogleAPIError, auth_exc.GoogleAuthError, TimeoutError)


class GcpMetrics:
    def __init__(
        self,
        client: Any | None = None,
        *,
        clock: Clock | None = None,
        ingestion_lag_s: float = 240.0,
    ) -> None:
        self._client = client
        self._clock = clock or SystemClock()
        self._lag = timedelta(seconds=ingestion_lag_s)

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = monitoring_v3.MetricServiceAsyncClient()
        return self._client

    @staticmethod
    def _base_filter(metric: str, service: ServiceRef) -> str:
        return (
            f"metric.type={quote(metric)}"
            f' AND resource.type="cloud_run_revision"'
            f" AND resource.labels.service_name={quote(service.name)}"
            f" AND resource.labels.location={quote(service.region)}"
        )

    async def _list(
        self,
        service: ServiceRef,
        metric: str,
        start: datetime,
        end: datetime,
        aggregation: monitoring_v3.Aggregation,
    ) -> list[Any]:
        request = monitoring_v3.ListTimeSeriesRequest(
            name=f"projects/{service.project}",
            filter=self._base_filter(metric, service),
            interval=monitoring_v3.TimeInterval(start_time=start, end_time=end),
            aggregation=aggregation,
            view=monitoring_v3.ListTimeSeriesRequest.TimeSeriesView.FULL,
        )
        pager = await self._get_client().list_time_series(request=request)
        return [ts async for ts in pager]

    async def _request_counts(
        self, service: ServiceRef, start: datetime, end: datetime
    ) -> dict[str, dict[datetime, list[int]]]:
        aggregation = monitoring_v3.Aggregation(
            alignment_period=ALIGNMENT,
            per_series_aligner=monitoring_v3.Aggregation.Aligner.ALIGN_DELTA,
            cross_series_reducer=monitoring_v3.Aggregation.Reducer.REDUCE_NONE,
        )
        series = await self._list(service, REQUESTS_METRIC, start, end, aggregation)
        # revision -> minute end -> [requests, errors_5xx]
        out: dict[str, dict[datetime, list[int]]] = defaultdict(dict)
        for ts in series:
            revision = ts.metric.labels.get("revision") or ts.resource.labels.get(
                "revision_name", "unknown"
            )
            is_5xx = ts.metric.labels.get("status_class", "") == "5xx"
            for point in ts.points:
                minute_end = to_utc(point.interval.end_time)
                value = int(point.value.int64_value or point.value.double_value)
                cell = out[revision].setdefault(minute_end, [0, 0])
                cell[0] += value
                if is_5xx:
                    cell[1] += value
        return out

    async def _latencies(
        self, service: ServiceRef, start: datetime, end: datetime
    ) -> dict[str, dict[datetime, float]]:
        aggregation = monitoring_v3.Aggregation(
            alignment_period=ALIGNMENT,
            per_series_aligner=monitoring_v3.Aggregation.Aligner.ALIGN_DELTA,
            cross_series_reducer=monitoring_v3.Aggregation.Reducer.REDUCE_PERCENTILE_95,
            group_by_fields=["resource.labels.revision_name"],
        )
        series = await self._list(service, LATENCY_METRIC, start, end, aggregation)
        out: dict[str, dict[datetime, float]] = defaultdict(dict)
        for ts in series:
            revision = ts.resource.labels.get("revision_name", "")
            if not revision:
                continue
            for point in ts.points:
                out[revision][to_utc(point.interval.end_time)] = float(point.value.double_value)
        return out

    async def request_series(
        self, service: ServiceRef, start: datetime, end: datetime
    ) -> list[RevisionSeries]:
        try:
            counts, latencies = await asyncio.gather(
                self._request_counts(service, start, end),
                self._latencies_or_empty(service, start, end),
            )
        except GOOGLE_ERRORS as exc:
            raise telemetry_error("request series read failed", exc) from exc
        fresh = end <= self._clock.now() - self._lag
        result: list[RevisionSeries] = []
        for revision in sorted(counts):
            points = [
                MetricPoint(
                    start=minute_end - ALIGNMENT,
                    end=minute_end,
                    requests=requests,
                    errors_5xx=errors,
                    latency_p95_ms=latencies.get(revision, {}).get(minute_end),
                )
                for minute_end, (requests, errors) in sorted(counts[revision].items())
            ]
            result.append(RevisionSeries(revision=revision, points=points, fresh=fresh))
        return result

    async def _latencies_or_empty(
        self, service: ServiceRef, start: datetime, end: datetime
    ) -> dict[str, dict[datetime, float]]:
        try:
            return await self._latencies(service, start, end)
        except GOOGLE_ERRORS as exc:
            log.warning("latency query failed, continuing without p95: %s", type(exc).__name__)
            return {}
