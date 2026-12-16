"""Bounded reuse of shared viewer JSON within one PostgreSQL snapshot.

Only the three incident reads that are identical for every authorized viewer
participate. Never cache an identity, a decision request, an error or a session.
Use on a single PostgreSQL primary with ordinary MVCC tables. A change anywhere
in the database may cause misses, which is preferable to stale incident data.
"""

from __future__ import annotations

from collections import OrderedDict
from time import monotonic

from fastapi import Response
from sqlalchemy import String, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

type Key = tuple[object, ...]
_SNAPSHOT = select(func.pg_current_snapshot().cast(String))


class ReadCache:
    def __init__(self) -> None:
        self.lookup: AsyncEngine | None = None
        self.entries: OrderedDict[Key, tuple[float, bytes]] = OrderedDict()

    def open(self, url: str) -> None:
        # Only a single SELECT for the role and snapshot uses this pool. The
        # SELECT itself checks liveness. Never run writes in autocommit mode.
        self.lookup = create_async_engine(
            url,
            isolation_level="AUTOCOMMIT",
            pool_size=2,
            max_overflow=0,
            pool_timeout=2.0,
            skip_autocommit_rollback=True,
        )

    async def close(self) -> None:
        if self.lookup is not None:
            await self.lookup.dispose()
            self.lookup = None
        self.entries.clear()

    def get(self, key: Key) -> bytes | None:
        item = self.entries.get(key)
        if item is None:
            return None
        expires, data = item
        if monotonic() >= expires:
            del self.entries[key]
            return None
        self.entries.move_to_end(key)
        return data

    def put(self, key: Key, data: bytes) -> None:
        # At most 16 MiB of response bodies per process. Expiration is a
        # secondary bound. The full snapshot is part of the key on every hit.
        if len(data) > 65536:
            return
        self.entries[key] = (monotonic() + 5, data)
        self.entries.move_to_end(key)
        if len(self.entries) > 256:
            self.entries.popitem(last=False)


class ViewerRead:
    def __init__(self, session: AsyncSession, *parts: object) -> None:
        self.session = session
        self.cache: ReadCache | None = session.info.get("read_cache")
        self.key = (session.info.get("snapshot"), *parts)

    def hit(self) -> Response | None:
        if self.cache is not None and (body := self.cache.get(self.key)) is not None:
            return Response(body, media_type="application/json")
        return None

    async def store(self, body: bytes) -> Response:
        if self.cache is not None:
            # A miss uses a separate repeatable-read transaction for all data.
            # Never put a newer response under an older authorization snapshot.
            snapshot = await self.session.scalar(_SNAPSHOT)
            if snapshot == self.key[0]:
                self.cache.put(self.key, body)
        return Response(body, media_type="application/json")
