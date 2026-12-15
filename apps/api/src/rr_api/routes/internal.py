"""Routes called only by Google services (Pub/Sub, Cloud Tasks, Cloud Scheduler)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response, status

from rr_api.deps import ClockDep, SessionsDep
from rr_api.dispatch import CloudTasksDispatcher
from rr_api.intake import process_push
from rr_api.sweep import sweep
from rr_common.internal_auth import InternalCaller
from rr_common.logging import get_logger
from rr_db.engine import transaction
from rr_db.models import Job
from rr_domain.schemas import PubSubPush

router = APIRouter(prefix="/internal", tags=["internal"])
log = get_logger(__name__)


@router.post("/alerts/pubsub", status_code=status.HTTP_204_NO_CONTENT)
async def pubsub_alert(
    request: Request,
    push: PubSubPush,
    sessions: SessionsDep,
    clock: ClockDep,
    _: InternalCaller,
) -> Response:
    """Run the intake transaction, then acknowledge.

    Any 2xx acknowledges the message; anything else makes Pub/Sub redeliver. So an
    unparseable body is logged and acknowledged with 204 (not 400), otherwise it would
    loop until the dead-letter topic takes it. A database error returns 500 on purpose:
    nothing was committed, and the redelivery will be processed exactly once.
    """
    async with transaction(sessions) as session:
        result = await process_push(session, push, clock.now())
    if result.job_id is not None:
        await _dispatch_now(request, sessions, result.job_id)
    log.info(
        "alert_intake",
        status=result.status,
        message_id=push.message.message_id,
        incident_id=str(result.incident_id) if result.incident_id else None,
        detail=result.detail,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/sweep")
async def run_sweep(
    request: Request, sessions: SessionsDep, clock: ClockDep, _: InternalCaller
) -> dict[str, Any]:
    """Cloud Scheduler, every minute. Safe to run concurrently and repeatedly."""
    result = await sweep(sessions, clock.now(), dispatcher(request))
    log.info("sweep", **result.as_dict())
    return result.as_dict()


def dispatcher(request: Request) -> CloudTasksDispatcher:
    d: CloudTasksDispatcher | None = getattr(request.app.state, "dispatcher", None)
    if d is None:
        d = CloudTasksDispatcher(request.app.state.settings)
        request.app.state.dispatcher = d
    return d


async def _dispatch_now(request: Request, sessions: SessionsDep, job_id: object) -> None:
    """Best effort after commit, so work starts at once; the sweep catches anything lost."""
    d = dispatcher(request)
    if d.settings.job_dispatch != "cloud_tasks":
        return
    async with sessions() as s:
        job = await s.get(Job, job_id)
    if job is not None and job.status == "pending":
        await d.dispatch([job])
