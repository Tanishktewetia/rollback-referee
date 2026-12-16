"""Keep Supabase's Data API out of the referee's tables.

Supabase serves every table in ``public`` over its Data API and, by default, grants the
``anon`` and ``authenticated`` roles full rights on tables the ``postgres`` role creates.
The anon key is public, so without this anyone could add themselves to ``operators``.

- Row-level security on every table, with no policies: roles other than the owner see
  no rows and can write none. The referee connects as the owner, which it doesn't limit.
- Where those roles exist (Supabase), revoke what they hold now and what they would get
  on tables created later. A plain Postgres has no such roles and skips this.

A later migration that adds a table must enable row-level security on it;
tests/db/test_supabase_exposure.py fails otherwise.
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE t record; r record; k text;
        BEGIN
          FOR t IN SELECT c.oid::regclass AS name FROM pg_class c
                   WHERE c.relnamespace = current_schema()::regnamespace
                     AND c.relkind IN ('r', 'p') LOOP
            EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', t.name);
          END LOOP;
          FOR r IN SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated') LOOP
            FOREACH k IN ARRAY ARRAY['TABLES', 'SEQUENCES', 'FUNCTIONS'] LOOP
              EXECUTE format('REVOKE ALL ON ALL %s IN SCHEMA %I FROM %I',
                             k, current_schema(), r.rolname);
              EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I REVOKE ALL ON %s FROM %I',
                             current_schema(), k, r.rolname);
            END LOOP;
          END LOOP;
        END $$
        """
    )


def downgrade() -> None:
    # The revoked privileges are not given back: nothing in the referee used them.
    op.execute(
        """
        DO $$
        DECLARE t record;
        BEGIN
          FOR t IN SELECT c.oid::regclass AS name FROM pg_class c
                   WHERE c.relnamespace = current_schema()::regnamespace
                     AND c.relkind IN ('r', 'p') LOOP
            EXECUTE format('ALTER TABLE %s DISABLE ROW LEVEL SECURITY', t.name);
          END LOOP;
        END $$
        """
    )
