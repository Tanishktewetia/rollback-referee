"""The synthetic business probe and its results.

``CheckoutProbe`` POSTs a test order to ``/checkout`` of one revision and records whether
the business flow worked (HTTP 200 and an ``order_id`` in the JSON body), which a plain
HTTP health check would miss. The probe job logs ``probe_log_record(result)`` as one JSON
line per run; ``GcpProbeResults`` reads those lines back from Cloud Logging.

Known limitations:

- ``base_url_for_revision`` receives ``""`` when ``run_once(None)`` probes the service's
  main URL. Revision tag URLs (``https://<tag>---<host>``) need a traffic tag per revision.
- ``GcpProbeResults`` filters on the log message and revision only: the probe records carry
  no service name, so one project's probe logs are assumed to belong to one service.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from google.cloud.logging_v2.services.logging_service_v2 import LoggingServiceV2AsyncClient

from rr_domain.ports import Clock, ServiceRef, SystemClock
from rr_domain.schemas import ProbeResult
from rr_telemetry.logs import list_entries, payload_to_dict, rfc3339
from rr_telemetry.monitoring import GOOGLE_ERRORS, quote, telemetry_error, to_utc

PROBE_BODY: dict[str, Any] = {
    "items": [{"sku": "probe-sku", "qty": 1, "price_cents": 100}],
    "test_order": True,
}
PROBE_TIMEOUT_S = 10.0
MAX_PROBE_ENTRIES = 1000


def tag_url(service_url: str, tag: str) -> str:
    """``https://svc-hash-uc.a.run.app`` + ``tag`` -> ``https://tag---svc-hash-uc.a.run.app``."""
    prefix = "https://"
    if not service_url.startswith(prefix):
        raise ValueError(f"expected an https:// service URL, got {service_url!r}")
    return f"{prefix}{tag}---{service_url[len(prefix) :]}"


class CheckoutProbe:
    def __init__(
        self,
        base_url_for_revision: Callable[[str], str],
        http: httpx.AsyncClient,
        clock: Clock | None = None,
    ) -> None:
        self._base_url = base_url_for_revision
        self._http = http
        self._clock = clock or SystemClock()

    async def run_once(self, revision: str | None) -> ProbeResult:
        url = self._base_url(revision or "").rstrip("/") + "/checkout"
        at = self._clock.now()
        try:
            response = await self._http.post(url, json=PROBE_BODY, timeout=PROBE_TIMEOUT_S)
        except httpx.HTTPError as exc:
            return ProbeResult(
                at=at,
                revision=revision,
                passed=False,
                detail=f"request failed: {type(exc).__name__}",
            )
        order_id: str | None = None
        detail = ""
        if response.status_code == 200:
            try:
                body = response.json()
            except ValueError:
                body = None
            value = body.get("order_id") if isinstance(body, dict) else None
            if value:
                order_id = str(value)
            else:
                detail = "200 without order_id"
        else:
            detail = f"unexpected status {response.status_code}"
        return ProbeResult(
            at=at,
            revision=revision,
            passed=order_id is not None,
            status_code=response.status_code,
            order_id=order_id,
            detail=detail,
        )


def probe_log_record(result: ProbeResult) -> dict[str, Any]:
    """The JSON line the probe job logs for one run (read back by ``GcpProbeResults``)."""
    return {
        "message": "probe_result",
        "passed": result.passed,
        "status_code": result.status_code,
        "order_id": result.order_id,
        "revision": result.revision,
        "detail": result.detail,
    }


def probe_log_line(result: ProbeResult) -> str:
    return json.dumps(probe_log_record(result), separators=(",", ":"))


class GcpProbeResults:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = LoggingServiceV2AsyncClient()
        return self._client

    async def probe_results(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ProbeResult]:
        parts = [
            'jsonPayload.message="probe_result"',
            f'timestamp>="{rfc3339(start)}"',
            f'timestamp<"{rfc3339(end)}"',
        ]
        if revision:
            parts.append(f"jsonPayload.revision={quote(revision)}")
        try:
            entries = await list_entries(
                self._get_client(), service.project, " AND ".join(parts), limit=MAX_PROBE_ENTRIES
            )
        except GOOGLE_ERRORS as exc:
            raise telemetry_error("probe log read failed", exc) from exc
        results: list[ProbeResult] = []
        for entry in entries:
            payload = payload_to_dict(entry)
            status = payload.get("status_code")
            results.append(
                ProbeResult(
                    at=to_utc(entry.timestamp),
                    revision=payload.get("revision") or None,
                    passed=bool(payload.get("passed")),
                    status_code=int(status) if status is not None else None,
                    order_id=payload.get("order_id") or None,
                    detail=str(payload.get("detail") or ""),
                )
            )
        return sorted(results, key=lambda r: r.at)
