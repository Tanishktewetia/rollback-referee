"""Who am I, and (local development only) a dev sign-in for the dashboard.

GET  /v1/me            any operator   subject, email, role
POST /v1/dev/session   nobody         AUTH_MODE=dev and APP_ENV local/test only: registers
                                      a dev operator and returns a short-lived HS256 token

The dev route isn't registered at all unless both conditions hold, and Settings refuses
AUTH_MODE=dev in staging and production, so it can't exist there.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import insert

from rr_api.auth import Viewer, mint_dev_token
from rr_api.deps import SessionsDep, SettingsDep
from rr_db.engine import transaction
from rr_db.models import Operator

router = APIRouter(prefix="/v1", tags=["session"])
dev_router = APIRouter(prefix="/v1/dev", tags=["dev"])

DEV_TOKEN_TTL = timedelta(hours=8)


class Me(BaseModel):
    subject: str
    email: str
    role: str


@router.get("/me", response_model=Me)
async def me(principal: Viewer) -> Me:
    return Me(subject=principal.subject, email=principal.email, role=principal.role)


class DevSessionIn(BaseModel):
    email: str = Field(default="dev-operator@example.com", max_length=200)
    role: Literal["viewer", "operator"] = "operator"


class DevSessionOut(BaseModel):
    token: str
    expires_in_s: int
    me: Me


@dev_router.post("/session", response_model=DevSessionOut)
async def dev_session(
    body: DevSessionIn, settings: SettingsDep, sessions: SessionsDep
) -> DevSessionOut:
    subject = "dev:" + re.sub(r"[^a-z0-9@._-]", "", body.email.lower())
    async with transaction(sessions) as s:
        await s.execute(
            insert(Operator)
            .values(id=uuid.uuid4(), subject=subject, email=body.email, role=body.role)
            .on_conflict_do_update(
                index_elements=["subject"], set_={"email": body.email, "role": body.role}
            )
        )
    # Wall-clock time on purpose: the token's exp is checked against real time, not the
    # app's injectable clock.
    token = mint_dev_token(settings, subject, body.email, datetime.now(UTC), DEV_TOKEN_TTL)
    return DevSessionOut(
        token=token,
        expires_in_s=int(DEV_TOKEN_TTL.total_seconds()),
        me=Me(subject=subject, email=body.email, role=body.role),
    )
