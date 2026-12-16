"""Every session carries timeouts, so one stuck query or transaction can't hold the
database hostage (statement, lock wait, and idle inside a transaction)."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from rr_db.engine import make_engine

pytestmark = pytest.mark.integration


async def test_sessions_carry_timeouts(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        shown = {
            name: await conn.scalar(text(f"SHOW {name}"))
            for name in ("statement_timeout", "lock_timeout", "idle_in_transaction_session_timeout")
        }
    assert shown == {
        "statement_timeout": "30s",
        "lock_timeout": "10s",
        "idle_in_transaction_session_timeout": "1min",
    }


async def test_a_held_lock_fails_fast_instead_of_hanging(database_url: str) -> None:
    eng = make_engine(database_url, lock_timeout_ms=200)
    try:
        async with eng.connect() as holder, eng.connect() as waiter:
            await holder.begin()
            await holder.execute(text("LOCK TABLE services IN ACCESS EXCLUSIVE MODE"))
            await waiter.begin()
            with pytest.raises(OperationalError, match="lock timeout"):  # the API maps it to 503
                async with asyncio.timeout(5):
                    await waiter.execute(text("SELECT count(*) FROM services"))
    finally:
        await eng.dispose()
