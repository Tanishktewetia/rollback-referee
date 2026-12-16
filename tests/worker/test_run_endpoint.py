"""The Cloud Tasks entry point of the worker and the executor.

The sweep may queue a second task for a job that is already running (a new task name each
minute, so a lost task is replaced). Cloud Tasks retries any non-2xx reply, so a task for a
job that is leased, done or gone is acknowledged as a no-op instead of failing and being
retried three more times.
"""

from __future__ import annotations

import uuid
from types import ModuleType

import httpx
import pytest

import rr_executor.main as executor_main
import rr_worker.main as worker_main
from rr_worker.investigation import WorkerDeps


@pytest.mark.parametrize("module", [worker_main, executor_main], ids=["worker", "executor"])
async def test_a_task_for_a_job_that_cannot_run_is_acknowledged(
    module: ModuleType, deps: WorkerDeps
) -> None:
    app = module.create_app(deps.settings)
    app.state.deps = deps  # lifespan does not run under ASGITransport
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(f"/internal/jobs/{uuid.uuid4()}/run")
    assert r.status_code == 200
    assert r.json() == {"ran": False}
