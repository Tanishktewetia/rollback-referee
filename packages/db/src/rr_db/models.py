"""SQLAlchemy 2 models for the 11 tables.

All keys are UUIDs, all timestamps are UTC ``timestamptz``, and anything that changes
carries a ``version`` integer for optimistic locking. Constraints that carry design
weight (dedup, one decision per proposal, the per-service execution lock, insert-only
evidence and audit) live in the database, not just in code.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from rr_domain.states import ActionState, IncidentState

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def _in(column: str, values: list[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


INCIDENT_STATES = [s.value for s in IncidentState]
ACTION_STATES = [s.value for s in ActionState]
LOCKING = "state IN ('APPROVED', 'EXECUTING', 'UNKNOWN')"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        dict[str, Any]: JSONB,
        list[Any]: JSONB,
        datetime: DateTime(timezone=True),
        uuid.UUID: UUID(as_uuid=True),
    }


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(server_default=func.now())


class Service(Base):
    """The allowlist. An alert for a service not in this table never opens an incident."""

    __tablename__ = "services"
    __table_args__ = (UniqueConstraint("project", "region", "env", "name"),)

    id: Mapped[uuid.UUID] = _pk()
    project: Mapped[str] = mapped_column(String(128))
    region: Mapped[str] = mapped_column(String(64))
    env: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(128))
    owner: Mapped[str] = mapped_column(String(128), default="")
    rollback_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    probe_id: Mapped[str | None] = mapped_column(String(128))
    policy_version: Mapped[str] = mapped_column(String(32), default="v1")
    created_at: Mapped[datetime] = _created()


class Operator(Base):
    """Roles live here; identity comes from the verified JWT ``sub``."""

    __tablename__ = "operators"
    __table_args__ = (CheckConstraint(_in("role", ["viewer", "operator"]), name="role"),)

    id: Mapped[uuid.UUID] = _pk()
    subject: Mapped[str] = mapped_column(String(255), unique=True)
    email: Mapped[str] = mapped_column(String(255), default="")
    role: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = _created()


class AlertEvent(Base):
    __tablename__ = "alert_events"
    __table_args__ = (
        UniqueConstraint("provider", "message_id"),
        CheckConstraint(_in("event_type", ["open", "closed", "test"]), name="event_type"),
        Index("ix_alert_events_key", "provider", "provider_incident_key"),
    )

    id: Mapped[uuid.UUID] = _pk()
    provider: Mapped[str] = mapped_column(String(32))
    message_id: Mapped[str] = mapped_column(String(255))
    provider_incident_key: Mapped[str] = mapped_column(String(255))
    event_type: Mapped[str] = mapped_column(String(16))
    occurred_at: Mapped[datetime | None]
    received_at: Mapped[datetime] = _created()
    payload: Mapped[dict[str, Any]]
    service_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("services.id"))
    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("incidents.id"))


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint(_in("state", INCIDENT_STATES), name="state"),
        # One live incident per provider key; after RESOLVED a new alert opens a new row.
        Index(
            "uq_incidents_live_key",
            "service_id",
            "provider_incident_key",
            unique=True,
            postgresql_where=text("state <> 'RESOLVED'"),
        ),
        Index("ix_incidents_state_opened", "state", "opened_at"),
        Index("ix_incidents_opened_id", "opened_at", "id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    service_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("services.id"))
    provider_incident_key: Mapped[str] = mapped_column(String(255))
    state: Mapped[str] = mapped_column(String(32), default=IncidentState.OPEN.value)
    severity: Mapped[str] = mapped_column(String(32), default="unknown")
    symptom: Mapped[str] = mapped_column(String(32), default="5xx_spike")
    summary: Mapped[str] = mapped_column(Text, default="")
    telemetry_source: Mapped[str | None] = mapped_column(String(128))
    opened_at: Mapped[datetime]
    closed_signal_at: Mapped[datetime | None]
    resolved_at: Mapped[datetime | None]
    escalation_reason: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class Investigation(Base):
    __tablename__ = "investigations"
    __table_args__ = (
        UniqueConstraint("incident_id", "attempt"),
        CheckConstraint(
            _in("status", ["pending", "running", "completed", "failed"]), name="status"
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id"))
    attempt: Mapped[int] = mapped_column(Integer)
    cutoff_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(16), default="pending")
    model_id: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    report: Mapped[dict[str, Any] | None]
    report_source: Mapped[str | None] = mapped_column(String(16))  # model | fallback
    features: Mapped[dict[str, Any] | None]
    policy_outcome: Mapped[str | None] = mapped_column(String(16))  # eligible | blocked
    policy_reasons: Mapped[list[Any] | None]
    tool_calls: Mapped[list[Any] | None]
    validation_errors: Mapped[list[Any] | None]
    unsupported_claims_before_validation: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6), default=Decimal(0))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()


class Evidence(Base):
    """Insert-only: a trigger rejects UPDATE and DELETE."""

    __tablename__ = "evidence"
    __table_args__ = (
        UniqueConstraint("investigation_id", "evidence_key"),
        Index("ix_evidence_investigation_kind", "investigation_id", "kind"),
    )

    id: Mapped[uuid.UUID] = _pk()
    investigation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("investigations.id"))
    evidence_key: Mapped[str] = mapped_column(String(64))  # ev-<kind>-<n>
    kind: Mapped[str] = mapped_column(String(48))
    window_start: Mapped[datetime | None]
    window_end: Mapped[datetime | None]
    revision: Mapped[str | None] = mapped_column(String(128))
    observations: Mapped[dict[str, Any]]
    source_locator: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()


class Action(Base):
    __tablename__ = "actions"
    __table_args__ = (
        CheckConstraint(_in("state", ACTION_STATES), name="state"),
        # The execution lock: at most one action per service may be in flight.
        Index(
            "uq_actions_service_in_flight",
            "service_id",
            unique=True,
            postgresql_where=text(LOCKING),
        ),
        Index("ix_actions_incident", "incident_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id"))
    investigation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("investigations.id"))
    service_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("services.id"))
    type: Mapped[str] = mapped_column(String(32), default="traffic_shift")
    target_revision: Mapped[str] = mapped_column(String(128))
    before_traffic: Mapped[list[Any]]
    after_traffic: Mapped[list[Any]]
    service_etag: Mapped[str] = mapped_column(String(255))
    evidence_ids: Mapped[list[Any]]
    policy_version: Mapped[str] = mapped_column(String(32))
    proposal_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime]
    state: Mapped[str] = mapped_column(String(16), default=ActionState.PROPOSED.value)
    provider_operation: Mapped[str | None] = mapped_column(String(512))
    retried: Mapped[bool] = mapped_column(Boolean, default=False)
    applied_at: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class Decision(Base):
    __tablename__ = "decisions"
    __table_args__ = (CheckConstraint(_in("decision", ["approve", "reject"]), name="decision"),)

    id: Mapped[uuid.UUID] = _pk()
    # One terminal decision per proposal.
    action_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("actions.id"), unique=True)
    actor_id: Mapped[str] = mapped_column(String(255))
    decision: Mapped[str] = mapped_column(String(16))
    proposal_hash: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text, default="")
    decided_at: Mapped[datetime]


class VerificationRun(Base):
    __tablename__ = "verification_runs"
    __table_args__ = (
        Index("ix_verification_incident_started", "incident_id", "started_at"),
        CheckConstraint(
            _in(
                "outcome",
                [
                    "pending",
                    "recovered",
                    "recovery_failed",
                    "inconclusive_low_traffic",
                    "telemetry_unavailable",
                ],
            ),
            name="outcome",
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id"))
    action_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("actions.id"))
    policy_version: Mapped[str] = mapped_column(String(32))
    observe_from: Mapped[datetime]
    deadline_at: Mapped[datetime]
    windows: Mapped[list[Any]] = mapped_column(default=list)
    probe_results: Mapped[list[Any]] = mapped_column(default=list)
    outcome: Mapped[str] = mapped_column(String(32), default="pending")
    reasons: Mapped[list[Any]] = mapped_column(default=list)
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    version: Mapped[int] = mapped_column(Integer, default=1)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            _in("status", ["pending", "running", "done", "failed", "cancelled"]), name="status"
        ),
        Index("ix_jobs_status_next_run", "status", "next_run_at"),
    )

    id: Mapped[uuid.UUID] = _pk()
    type: Mapped[str] = mapped_column(String(32))
    aggregate_id: Mapped[uuid.UUID]
    dedup_key: Mapped[str] = mapped_column(String(255), unique=True)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    lease_until: Mapped[datetime | None]
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    fencing_token: Mapped[int] = mapped_column(BigInteger, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    next_run_at: Mapped[datetime]
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class AuditEvent(Base):
    """Insert-only: a trigger rejects UPDATE and DELETE, and the app role has no grant."""

    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_incident_at", "incident_id", "at"),
        Index("ix_audit_incident_seq", "incident_id", "seq"),
    )

    id: Mapped[uuid.UUID] = _pk()
    incident_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("incidents.id"))
    actor: Mapped[str] = mapped_column(String(255))
    event_type: Mapped[str] = mapped_column(String(64))
    correlation_id: Mapped[str | None] = mapped_column(String(128))
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)
    at: Mapped[datetime]
    # Insertion order. Events in one transaction share ``at``; this orders the timeline.
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True)
