"""Order audit events: add an identity sequence.

Events written in one transaction share the same ``at``, so the timeline needs an
insertion order. ALTER TABLE doesn't fire the insert-only row triggers.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "audit_events",
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
    )
    op.create_unique_constraint("uq_audit_events_seq", "audit_events", ["seq"])
    op.create_index("ix_audit_incident_seq", "audit_events", ["incident_id", "seq"])


def downgrade() -> None:
    op.drop_index("ix_audit_incident_seq", table_name="audit_events")
    op.drop_constraint("uq_audit_events_seq", "audit_events", type_="unique")
    op.drop_column("audit_events", "seq")
