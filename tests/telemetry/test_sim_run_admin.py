"""SimRunAdmin maps bad simulator responses onto the Run Admin port's errors (EC-EXE-010)."""

from __future__ import annotations

import httpx
import pytest

from rr_domain.ports import RunAdminError, ServiceRef
from rr_telemetry.sim import SimRunAdmin

REF = ServiceRef(project="sim", region="us-central1", env="staging", name="checkout")


def sim(body: bytes) -> SimRunAdmin:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    http = httpx.AsyncClient(base_url="http://sim", transport=httpx.MockTransport(handler))
    return SimRunAdmin("http://sim", client=http)


@pytest.mark.parametrize(
    "body",
    [
        b"<html>gateway</html>",  # not JSON
        b'{"name": "checkout"}',  # JSON, wrong shape
        b"[]",  # JSON, not an object
    ],
)
async def test_unreadable_responses_are_run_admin_errors(body: bytes) -> None:
    admin = sim(body)
    with pytest.raises(RunAdminError):
        await admin.get_service(REF)
    with pytest.raises(RunAdminError):
        await admin.get_operation("operations/op1")
