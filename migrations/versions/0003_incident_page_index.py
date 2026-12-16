"""Match the unfiltered dashboard's newest-first cursor order."""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Postgres can scan this index backwards for both descending keys.
    op.create_index("ix_incidents_opened_id", "incidents", ["opened_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_incidents_opened_id", table_name="incidents")
