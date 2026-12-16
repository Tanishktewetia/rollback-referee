"""Operator auth for /v1 routes: a verified JWT for identity, the operators table for role.

- ``AUTH_MODE=dev`` (local and tests only; settings refuse it elsewhere): HS256 tokens
  signed with ``DEV_JWT_SECRET``. ``python -m rr_api.cli token`` mints one.
- ``AUTH_MODE=supabase``: tokens Supabase signed, verified against its JWKS.

The token proves who the caller is. What they may do comes from ``operators.role``,
never from a claim in the token, so a role can be revoked without rotating keys.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Annotated, Literal

import jwt
from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import bindparam, select
from sqlalchemy.ext.asyncio import AsyncSession

from rr_api.deps import SessionsDep, SettingsDep
from rr_common.settings import Settings
from rr_db.models import Operator

Role = Literal["viewer", "operator"]
RANK: dict[str, int] = {"viewer": 1, "operator": 2}
DEV_ISSUER = "rollback-referee-dev"


@dataclass(frozen=True)
class Principal:
    subject: str
    email: str
    role: str

    @property
    def actor(self) -> str:
        return f"operator:{self.email or self.subject}"


def mint_dev_token(
    settings: Settings, subject: str, email: str, now: datetime, ttl: timedelta
) -> str:
    claims = {
        "sub": subject,
        "email": email,
        "aud": settings.supabase_audience,
        "iss": DEV_ISSUER,
        "iat": int(now.timestamp()),
        "exp": int((now + ttl).timestamp()),
    }
    return jwt.encode(claims, settings.dev_jwt_secret.get_secret_value(), algorithm="HS256")


@lru_cache(maxsize=4)
def _jwks(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, cache_keys=True, lifespan=3600)


def verify_token(settings: Settings, token: str) -> dict[str, object]:
    try:
        if settings.auth_mode == "dev":
            return jwt.decode(
                token,
                settings.dev_jwt_secret.get_secret_value(),
                algorithms=["HS256"],
                audience=settings.supabase_audience,
                issuer=DEV_ISSUER,
                options={"require": ["sub", "exp"]},
            )
        assert settings.supabase_jwks_url  # enforced by Settings
        key = _jwks(settings.supabase_jwks_url).get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            key.key,
            algorithms=["ES256", "RS256"],
            audience=settings.supabase_audience,
            options={"require": ["sub", "exp"]},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, f"invalid token: {exc}") from exc


_OPERATOR = select(Operator.email, Operator.role).where(Operator.subject == bindparam("subject"))
Authorization = Annotated[str | None, Header()]


async def _principal(
    settings: Settings,
    session: AsyncSession,
    authorization: str | None,
) -> Principal:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    claims = verify_token(settings, authorization.split(" ", 1)[1].strip())
    subject = str(claims["sub"])
    op = (await session.execute(_OPERATOR, {"subject": subject})).one_or_none()
    if op is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not a registered operator")
    return Principal(subject=subject, email=op.email or str(claims.get("email", "")), role=op.role)


def _check_role(principal: Principal, role: Role) -> Principal:
    if RANK.get(principal.role, 0) < RANK[role]:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"needs the {role} role")
    return principal


async def current_principal(
    settings: SettingsDep, sessions: SessionsDep, authorization: Authorization = None
) -> Principal:
    # Release the auth connection before a write opens its own transaction.
    async with sessions() as session:
        return await _principal(settings, session, authorization)


async def viewer_session(
    settings: SettingsDep, sessions: SessionsDep, authorization: Authorization = None
) -> AsyncIterator[AsyncSession]:
    """Use the role lookup's checkout for this read. Verify access on every request."""
    async with sessions() as session:
        _check_role(await _principal(settings, session, authorization), "viewer")
        yield session


def require(role: Role):  # type: ignore[no-untyped-def]
    async def check(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        return _check_role(principal, role)

    return check


ViewerSession = Annotated[AsyncSession, Depends(viewer_session, scope="function")]
Viewer = Annotated[Principal, Depends(require("viewer"))]
OperatorRole = Annotated[Principal, Depends(require("operator"))]
