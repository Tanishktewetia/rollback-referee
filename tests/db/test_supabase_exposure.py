"""Supabase serves every table in ``public`` through its Data API, and its default
privileges give the ``anon`` and ``authenticated`` roles full rights on any table the
``postgres`` role creates. The anon key is public (it is in the dashboard bundle), so
without row-level security and a revoke, anyone could insert themselves into
``operators`` and approve a rollback. The referee connects as the table owner, which
row-level security does not restrict."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from tests.conftest import _migrate

pytestmark = pytest.mark.integration

API_ROLES = ("anon", "authenticated")


async def test_every_table_has_row_level_security(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        open_tables = (
            await conn.execute(
                text(
                    "SELECT relname FROM pg_class"
                    " WHERE relnamespace = current_schema()::regnamespace"
                    " AND relkind IN ('r', 'p') AND NOT relrowsecurity ORDER BY relname"
                )
            )
        ).scalars()
        assert list(open_tables) == []


async def test_a_supabase_shaped_database_gives_its_api_roles_nothing(database_url: str) -> None:
    name = f"rr_supabase_{uuid.uuid4().hex[:8]}"
    admin = create_async_engine(database_url, isolation_level="AUTOCOMMIT")
    target_url = make_url(database_url).set(database=name)
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
            for role in (*API_ROLES, "rls_probe"):
                await conn.execute(
                    text(
                        "DO $$ BEGIN IF NOT EXISTS"
                        f" (SELECT 1 FROM pg_roles WHERE rolname = '{role}')"
                        f" THEN CREATE ROLE {role} NOLOGIN; END IF; END $$"
                    )
                )
        target = create_async_engine(target_url, isolation_level="AUTOCOMMIT")
        try:
            async with target.connect() as conn:
                # What a new Supabase project ships with, for tables the owner creates.
                for kind in ("TABLES", "SEQUENCES", "FUNCTIONS"):
                    await conn.execute(
                        text(
                            f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON {kind}"
                            f" TO {', '.join(API_ROLES)}"
                        )
                    )
            _migrate(target_url.render_as_string(hide_password=False))

            async with target.connect() as conn:
                grants = (
                    await conn.execute(
                        text(
                            "SELECT grantee, table_name, privilege_type"
                            " FROM information_schema.role_table_grants"
                            " WHERE table_schema = 'public'"
                            " AND grantee IN ('anon', 'authenticated')"
                        )
                    )
                ).all()
                assert grants == []
                # Tables created later by the owner get nothing either.
                await conn.execute(text("CREATE TABLE later_table (id int)"))
                assert not await conn.scalar(
                    text("SELECT has_table_privilege('anon', 'later_table', 'SELECT')")
                )

                # Row-level security holds even for a role that was granted the table.
                await conn.execute(
                    text(
                        "INSERT INTO operators (id, subject, email, role)"
                        " VALUES (gen_random_uuid(), 'real-operator', 'op@example.com', 'operator')"
                    )
                )
                await conn.execute(text("GRANT SELECT, INSERT ON operators TO rls_probe"))
                await conn.execute(text("SET ROLE rls_probe"))
                assert await conn.scalar(text("SELECT count(*) FROM operators")) == 0
                with pytest.raises(DBAPIError, match="row-level security"):
                    await conn.execute(
                        text(
                            "INSERT INTO operators (id, subject, email, role)"
                            " VALUES (gen_random_uuid(), 'intruder', 'x@example.com', 'operator')"
                        )
                    )
                await conn.execute(text("RESET ROLE"))
        finally:
            await target.dispose()
    finally:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            await conn.execute(text("DROP ROLE IF EXISTS rls_probe"))
        await admin.dispose()
