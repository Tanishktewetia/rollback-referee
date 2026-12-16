"""Hand due jobs to Cloud Tasks (JOB_DISPATCH=cloud_tasks). Locally the services poll.

Postgres stays the source of truth: a Cloud Task only says "run job <id> now". Task
names include the job's next_run_at, so a sweep that runs twice creates one task, and a
rescheduled job gets a new one. A lost task is harmless: the next sweep finds the job
still due and dispatches it again.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol

from rr_common.logging import get_logger
from rr_common.settings import Settings
from rr_db.models import Job

log = get_logger(__name__)

EXECUTOR_JOB_TYPES = frozenset({"execute", "reconcile"})


class TasksClient(Protocol):
    async def create_task(self, *, parent: str, task: Any) -> Any: ...


def target_base(settings: Settings, job_type: str) -> str | None:
    return settings.executor_url if job_type in EXECUTOR_JOB_TYPES else settings.worker_url


class CloudTasksDispatcher:
    def __init__(self, settings: Settings, client: TasksClient | None = None):
        self.settings = settings
        self._client = client

    def _get_client(self) -> TasksClient:
        if self._client is None:
            from google.cloud import tasks_v2

            self._client = tasks_v2.CloudTasksAsyncClient()
        return self._client

    async def dispatch(self, jobs: list[Job], now: datetime | None = None) -> int:
        s = self.settings
        # Cloud Tasks keeps a used task name for about an hour, even after the queue gave up
        # on it. The minute in the name dedups dispatches within a sweep minute and lets the
        # next sweep send a job whose task was dropped. Claiming is still the guard: a job
        # that is already running ignores a second task.
        minute = int((now or datetime.now(UTC)).timestamp() // 60)
        if s.job_dispatch != "cloud_tasks" or not jobs:
            return 0
        if not s.cloud_tasks_queue or not s.tasks_service_account:
            log.error(
                "dispatch_misconfigured", detail="CLOUD_TASKS_QUEUE and TASKS_SERVICE_ACCOUNT"
            )
            return 0
        from google.api_core import exceptions as gexc
        from google.cloud import tasks_v2

        client = self._get_client()
        sent = 0
        for job in jobs:
            base = target_base(s, job.type)
            if not base:
                log.error("dispatch_no_target", job_type=job.type)
                continue
            base = base.rstrip("/")
            due = int(job.next_run_at.timestamp())
            name = f"{s.cloud_tasks_queue}/tasks/{job.id.hex}-{due}-{minute}"
            task = tasks_v2.Task(
                name=name,
                http_request=tasks_v2.HttpRequest(
                    http_method=tasks_v2.HttpMethod.POST,
                    url=f"{base}/internal/jobs/{job.id}/run",
                    oidc_token=tasks_v2.OidcToken(
                        service_account_email=s.tasks_service_account, audience=base
                    ),
                ),
            )
            try:
                await client.create_task(parent=s.cloud_tasks_queue, task=task)
                sent += 1
            except gexc.AlreadyExists:
                continue
            except gexc.GoogleAPICallError as exc:
                log.warning("dispatch_failed", job_id=str(job.id), error=str(exc))
        return sent
