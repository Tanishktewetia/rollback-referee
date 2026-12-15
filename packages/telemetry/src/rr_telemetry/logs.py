"""Error groups from Cloud Logging.

``GcpErrorGroups`` lists ``severity>=ERROR`` entries of one service (optionally one
revision) and groups them by a normalised fingerprint, mirroring the fixture adapter.

Known limitations:

- At most 1000 entries are read, oldest first (``timestamp asc``), so a flood of errors
  yields counts that undercount the window; ``first_seen`` is the earliest entry read.
- ``example`` is the raw message truncated to 300 chars. No secret or PII redaction is
  done here; callers that persist it should sanitise first.
- Groups are keyed on (fingerprint, revision) so the same error on two revisions stays
  distinguishable.
"""

from __future__ import annotations

import importlib
import re
from datetime import datetime
from typing import Any

from google.cloud.logging_v2.services.logging_service_v2 import LoggingServiceV2AsyncClient
from google.cloud.logging_v2.types import ListLogEntriesRequest

from rr_domain.ports import ServiceRef
from rr_domain.schemas import ErrorGroup
from rr_telemetry.monitoring import GOOGLE_ERRORS, quote, telemetry_error, to_utc

# google.protobuf ships no type stubs here; load it dynamically so mypy sees Any.
_json_format: Any = importlib.import_module("google.protobuf.json_format")

MAX_ENTRIES = 1000
MAX_GROUPS = 10
EXAMPLE_CHARS = 300
FINGERPRINT_CHARS = 200

_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_HEX_PREFIXED = re.compile(r"\b0x[0-9a-f]+\b", re.I)
_LONG_HEX = re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{8,}\b", re.I)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_SPACES = re.compile(r"\s+")


def fingerprint(message: str) -> str:
    """Normalise the first line of a message so recurring errors share one fingerprint.

    UUIDs, hex tokens (``0x1f``, 8+ hex chars containing a digit) and numbers become
    ``<n>``; whitespace is collapsed and the result is capped at 200 chars.
    """
    lines = message.strip().splitlines()
    first = lines[0] if lines else ""
    for pattern in (_UUID, _HEX_PREFIXED, _LONG_HEX, _NUMBER):
        first = pattern.sub("<n>", first)
    return _SPACES.sub(" ", first).strip()[:FINGERPRINT_CHARS]


def payload_to_dict(entry: Any) -> dict[str, Any]:
    """The entry's ``json_payload`` as a plain dict (empty if it is not a JSON entry)."""
    pb = type(entry).pb(entry)
    if not pb.HasField("json_payload"):
        return {}
    return dict(_json_format.MessageToDict(pb.json_payload))


def raw_message(entry: Any) -> str:
    """JSON ``error`` field if present, else ``message``, else the text payload."""
    payload = payload_to_dict(entry)
    for key in ("error", "message", "msg"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
        if value:
            return str(value)
    return str(entry.text_payload or "")


def rfc3339(moment: datetime) -> str:
    return to_utc(moment).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


async def list_entries(
    client: Any, project: str, log_filter: str, *, limit: int, order_by: str = "timestamp asc"
) -> list[Any]:
    request = ListLogEntriesRequest(
        resource_names=[f"projects/{project}"],
        filter=log_filter,
        order_by=order_by,
        page_size=min(limit, MAX_ENTRIES),
    )
    pager = await client.list_log_entries(request=request)
    entries: list[Any] = []
    async for entry in pager:
        entries.append(entry)
        if len(entries) >= limit:
            break
    return entries


class GcpErrorGroups:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = LoggingServiceV2AsyncClient()
        return self._client

    @staticmethod
    def build_filter(
        service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> str:
        parts = [
            'resource.type="cloud_run_revision"',
            f"resource.labels.service_name={quote(service.name)}",
            f"resource.labels.location={quote(service.region)}",
            "severity>=ERROR",
            f'timestamp>="{rfc3339(start)}"',
            f'timestamp<"{rfc3339(end)}"',
        ]
        if revision:
            parts.append(f"resource.labels.revision_name={quote(revision)}")
        return " AND ".join(parts)

    async def error_groups(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ErrorGroup]:
        try:
            entries = await list_entries(
                self._get_client(),
                service.project,
                self.build_filter(service, start, end, revision),
                limit=MAX_ENTRIES,
            )
        except GOOGLE_ERRORS as exc:
            raise telemetry_error("error log read failed", exc) from exc
        groups: dict[tuple[str, str | None], ErrorGroup] = {}
        for entry in entries:
            message = raw_message(entry)
            rev = revision or entry.resource.labels.get("revision_name") or None
            key = (fingerprint(message), rev)
            seen = to_utc(entry.timestamp) if entry.timestamp else None
            group = groups.get(key)
            if group is None:
                groups[key] = ErrorGroup(
                    fingerprint=key[0],
                    count=1,
                    revision=rev,
                    example=message[:EXAMPLE_CHARS],
                    first_seen=seen,
                )
                continue
            group.count += 1
            if seen is not None and (group.first_seen is None or seen < group.first_seen):
                group.first_seen = seen
        ordered = sorted(groups.values(), key=lambda g: (-g.count, g.fingerprint))
        return ordered[:MAX_GROUPS]
