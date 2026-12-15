"""Routes called only by Google services (Pub/Sub, Cloud Tasks, Cloud Scheduler)."""

from __future__ import annotations

from fastapi import APIRouter, Response, status

from rr_api.deps import ClockDep, SessionsDep
from rr_api.intake import process_push
from rr_common.internal_auth import InternalCaller
from rr_common.logging import get_logger
from rr_db.engine import transaction
from rr_domain.schemas import PubSubPush

router = APIRouter(prefix="/internal", tags=["internal"])
log = get_logger(__name__)


@router.post("/alerts/pubsub", status_code=status.HTTP_204_NO_CONTENT)
async def pubsub_alert(
    push: PubSubPush, sessions: SessionsDep, clock: ClockDep, _: InternalCaller
) -> Response:
    """Run the intake transaction, then acknowledge.

    Any 2xx acknowledges the message; anything else makes Pub/Sub redeliver. So an
    unparseable body is logged and acknowledged with 204 (not 400), otherwise it would
    loop until the dead-letter topic takes it. A database error returns 500 on purpose:
    nothing was committed, and the redelivery will be processed exactly once.
    """
    async with transaction(sessions) as session:
        result = await process_push(session, push, clock.now())
    log.info(
        "alert_intake",
        status=result.status,
        message_id=push.message.message_id,
        incident_id=str(result.incident_id) if result.incident_id else None,
        detail=result.detail,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
