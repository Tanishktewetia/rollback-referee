"""Authentication for /internal/* routes, called only by Google services.

Pub/Sub push, Cloud Tasks and Cloud Scheduler all send a Google-signed OIDC token.
We verify the signature, the audience and (optionally) the service account email.
``INTERNAL_AUTH=none`` exists for local docker compose and is refused in staging.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, Request, status

from rr_common.settings import Settings


def _verify(token: str, audience: str | None) -> dict[str, Any]:
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    claims: dict[str, Any] = id_token.verify_oauth2_token(  # type: ignore[no-untyped-call]
        token, google_requests.Request(), audience=audience
    )
    return claims


async def require_internal(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> str:
    settings: Settings = request.app.state.settings
    if settings.internal_auth == "none":
        return "local"
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing OIDC token")
    from google.auth import exceptions as google_exceptions

    try:
        claims = await asyncio.to_thread(_verify, authorization[7:], settings.oidc_audience)
    except (ValueError, google_exceptions.GoogleAuthError) as exc:
        # A wrong issuer raises GoogleAuthError, not ValueError: it must still be a 401,
        # or Pub/Sub would treat the 500 as transient and redeliver forever.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid OIDC token") from exc
    email = str(claims.get("email", ""))
    if settings.oidc_allowed_emails and email not in settings.oidc_allowed_emails:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"{email} may not call internal routes")
    return email


InternalCaller = Annotated[str, Depends(require_internal)]
