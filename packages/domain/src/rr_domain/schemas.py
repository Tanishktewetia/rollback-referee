"""Pydantic schemas shared by every service.

Two of them are contracts with the outside world:

- ``MonitoringAlert`` parses Cloud Monitoring's Pub/Sub notification (schema 1.2). It
  ignores unknown keys because Google says the format may change.
- ``InvestigationReport`` is the model's output contract. It is sent to Gemini as the
  response schema and validated again on the way back. ``action_eligibility`` is
  deliberately absent: only the policy engine decides that.
"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# ---------------------------------------------------------------- alert intake


_EPOCH_MIN, _EPOCH_MAX = 946_684_800, 4_102_444_800  # 2000-01-01, 2100-01-01 UTC


class AlertResource(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: str = ""
    labels: dict[str, str] = Field(default_factory=dict)


class AlertIncident(BaseModel):
    model_config = ConfigDict(extra="ignore")

    incident_id: str
    scoping_project_id: str | None = None
    resource: AlertResource = Field(default_factory=AlertResource)
    resource_name: str | None = None
    started_at: int | None = None
    ended_at: int | None = None
    state: Literal["open", "closed"]
    policy_name: str | None = None
    condition_name: str | None = None
    summary: str | None = None
    url: str | None = None
    severity: str | None = None
    policy_user_labels: dict[str, str] = Field(default_factory=dict)

    @field_validator("state", mode="before")
    @classmethod
    def _lower_state(cls, v: Any) -> Any:
        return v.lower() if isinstance(v, str) else v

    @field_validator("started_at", "ended_at")
    @classmethod
    def _plausible_epoch_seconds(cls, v: int | None) -> int | None:
        # Milliseconds instead of seconds, or a garbage value, would otherwise crash later
        # with a 500 that Pub/Sub redelivers until the dead-letter topic takes it.
        if v is not None and not _EPOCH_MIN <= v < _EPOCH_MAX:
            raise ValueError(f"{v} is not a Unix time in seconds between 2000 and 2100")
        return v


class MonitoringAlert(BaseModel):
    """Cloud Monitoring Pub/Sub notification body (``version: "1.2"``)."""

    model_config = ConfigDict(extra="ignore")

    version: str
    incident: AlertIncident

    @property
    def is_test(self) -> bool:
        return self.version == "test"

    def started(self) -> datetime | None:
        ts = self.incident.started_at
        return datetime.fromtimestamp(ts, tz=UTC) if ts else None

    def ended(self) -> datetime | None:
        ts = self.incident.ended_at
        return datetime.fromtimestamp(ts, tz=UTC) if ts else None


class PubSubMessage(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    data: str = ""
    message_id: str = Field(alias="messageId")
    publish_time: str | None = Field(default=None, alias="publishTime")
    attributes: dict[str, str] = Field(default_factory=dict)

    def decoded(self) -> dict[str, Any]:
        """Decode the base64 JSON body. Raises ``ValueError`` if it is not JSON."""
        try:
            raw = base64.b64decode(self.data, validate=True)
            body = json.loads(raw)
        except (binascii.Error, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError(f"message {self.message_id} is not base64 JSON") from exc
        if not isinstance(body, dict):
            raise ValueError(f"message {self.message_id} is not a JSON object")
        return storable(body)  # type: ignore[no-any-return]


def storable(value: Any) -> Any:
    """Make every string Postgres can store. JSON allows "\\u0000" and a lone surrogate
    such as "\\ud800"; Postgres rejects NUL in text and JSONB, and a lone surrogate has no
    UTF-8 form. Either would fail the alert on every redelivery."""
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, dict):
        return {storable(k): storable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [storable(v) for v in value]
    return value


class PubSubPush(BaseModel):
    """Pub/Sub push envelope."""

    model_config = ConfigDict(extra="ignore")

    message: PubSubMessage
    subscription: str | None = None


# ---------------------------------------------------------------- model output


class Outcome(StrEnum):
    LIKELY_CAUSE = "likely_cause"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    NO_INCIDENT = "no_incident"


class Cause(StrEnum):
    REVISION_REGRESSION = "revision_regression"
    SHARED_DEPENDENCY = "shared_dependency"
    CAPACITY = "capacity"
    CONFIG_CHANGE = "config_change"
    UNKNOWN = "unknown"


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Hypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cause: Cause
    statement: str = Field(max_length=200)
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    confidence: Confidence


class InvestigationReport(BaseModel):
    """What the model returns. Ranked: ``hypotheses[0]`` is the top hypothesis."""

    model_config = ConfigDict(extra="forbid")

    outcome: Outcome
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    recommended_next_step: str = ""
    suspect_revision: str | None = None

    def top(self) -> Hypothesis | None:
        return self.hypotheses[0] if self.hypotheses else None

    def cited_ids(self) -> set[str]:
        ids: set[str] = set()
        for h in self.hypotheses:
            ids.update(h.supporting_evidence_ids)
            ids.update(h.contradicting_evidence_ids)
        return ids


# ---------------------------------------------------------------- telemetry shapes


class MetricName(StrEnum):
    ERROR_RATE = "error_rate"
    LATENCY_P95 = "latency_p95"
    REQUEST_COUNT = "request_count"


class WindowName(StrEnum):
    BASELINE = "baseline"
    INCIDENT = "incident"
    POST_CHANGE = "post_change"


class Symptom(StrEnum):
    FIVE_XX_SPIKE = "5xx_spike"
    LATENCY_SPIKE = "latency_spike"
    CRASH_LOOP = "crash_loop"


class MetricPoint(BaseModel):
    """One 1-minute sample for one revision. Rates are computed from the counts."""

    start: datetime
    end: datetime
    requests: int
    errors_5xx: int
    latency_p95_ms: float | None = None


class RevisionSeries(BaseModel):
    revision: str
    points: list[MetricPoint]
    fresh: bool = True  # False when the window reaches into the ingestion lag


class ErrorGroup(BaseModel):
    fingerprint: str
    count: int
    revision: str | None = None
    example: str
    first_seen: datetime | None = None


class TrafficTarget(BaseModel):
    model_config = ConfigDict(frozen=True)

    revision: str
    percent: int = Field(ge=0, le=100)


class RevisionInfo(BaseModel):
    name: str
    created_at: datetime
    image: str = ""
    env_fingerprint: str = ""  # hash of env vars and secrets refs, never their values
    labels: dict[str, str] = Field(default_factory=dict)


class TrafficChange(BaseModel):
    at: datetime
    traffic: list[TrafficTarget]


class RevisionHistory(BaseModel):
    revisions: list[RevisionInfo]
    traffic_changes: list[TrafficChange]
    current_traffic: list[TrafficTarget]
    etag: str


class ProbeResult(BaseModel):
    at: datetime
    revision: str | None = None
    passed: bool
    status_code: int | None = None
    order_id: str | None = None
    detail: str = ""


class Runbook(BaseModel):
    id: str
    service: str
    symptom: Symptom
    version: str  # git SHA of the runbook file
    conditions: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)


class ServiceSnapshot(BaseModel):
    """What the Run Admin API says about a service right now."""

    name: str
    etag: str
    generation: int
    traffic: list[TrafficTarget]
    revisions: list[RevisionInfo]


class EvidenceItem(BaseModel):
    """One stored evidence row as the model and the dashboard see it."""

    id: str  # ev-<kind>-<n>
    kind: str
    revision: str | None = None
    window_start: datetime | None = None
    window_end: datetime | None = None
    observations: dict[str, Any]
    source_locator: str
