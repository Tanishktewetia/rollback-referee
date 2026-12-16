"""HTTP clients for the two systems a scenario talks to: the referee and the simulated region."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx

# uvicorn closes an idle keep-alive connection after 5 s, and httpx also keeps one for 5 s.
# A request sent on a connection the server is closing at that moment gets "Server
# disconnected without sending a response". Dropping idle connections sooner on our side
# removes that race.
_LIMITS = httpx.Limits(keepalive_expiry=2.0)


class RefereeClient:
    """The operator's view: the public /v1 API through the edge load balancer."""

    def __init__(self, base_url: str, email: str, role: str = "operator") -> None:
        self.http = httpx.AsyncClient(base_url=base_url, timeout=20.0, limits=_LIMITS)
        self.email = email
        self.role = role
        self.token: str | None = None

    async def login(self) -> None:
        resp = await self.http.post(
            "/v1/dev/session", json={"email": self.email, "role": self.role}
        )
        resp.raise_for_status()
        self.token = resp.json()["token"]
        self.http.headers["authorization"] = f"Bearer {self.token}"

    async def _get(self, url: str, **params: Any) -> Any:
        for attempt in range(5):  # ride out a replica restart or a database blip
            try:
                resp = await self.http.get(url, params=params or None)
                if resp.status_code < 500:
                    resp.raise_for_status()
                    return resp.json()
            except httpx.TransportError:
                pass
            await asyncio.sleep(1 + attempt)
        raise RuntimeError(f"GET {url} kept failing")

    async def incidents(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            page = await self._get(
                "/v1/incidents", limit=100, **({"cursor": cursor} if cursor else {})
            )
            items.extend(page["items"])
            cursor = page.get("next_cursor")
            if not cursor:
                return items

    async def detail(self, incident_id: str) -> dict[str, Any]:
        return await self._get(f"/v1/incidents/{incident_id}")  # type: ignore[no-any-return]

    async def timeline(self, incident_id: str) -> list[dict[str, Any]]:
        data = await self._get(f"/v1/incidents/{incident_id}/timeline")
        return data["events"] if isinstance(data, dict) else data  # type: ignore[no-any-return]

    async def decide(self, action: dict[str, Any], decision: str, reason: str) -> httpx.Response:
        return await self.http.post(
            f"/v1/actions/{action['id']}/decision",
            json={
                "decision": decision,
                "proposal_hash": action["proposal_hash"],
                "expected_version": action["version"],
                "reason": reason,
            },
        )


class CloudClient:
    """The simulated region's control plane (deploys, load, faults) and its state."""

    def __init__(self, base_url: str) -> None:
        self.http = httpx.AsyncClient(base_url=base_url, timeout=20.0, limits=_LIMITS)

    async def create_service(self, project: str, **body: Any) -> dict[str, Any]:
        resp = await self.http.post("/control/services", json={"project": project, **body})
        resp.raise_for_status()
        return resp.json()  # type: ignore[no-any-return]

    def _path(self, project: str) -> str:
        return f"/control/services/{project}/us-central1/checkout"

    async def deploy(self, project: str, **body: Any) -> str:
        resp = await self.http.post(f"{self._path(project)}/deploy", json=body)
        resp.raise_for_status()
        return str(resp.json()["revision"])

    async def patch(self, project: str, **body: Any) -> dict[str, Any]:
        resp = await self.http.patch(self._path(project), json=body)
        resp.raise_for_status()
        return resp.json()  # type: ignore[no-any-return]

    async def set_traffic(self, project: str, traffic: dict[str, int]) -> dict[str, Any]:
        resp = await self.http.post(f"{self._path(project)}/traffic", json={"traffic": traffic})
        resp.raise_for_status()
        return resp.json()  # type: ignore[no-any-return]

    async def state(self, project: str) -> dict[str, Any]:
        for attempt in range(3):  # a read: safe to send again after a dropped connection
            try:
                resp = await self.http.get(self._path(project))
                break
            except httpx.TransportError:
                if attempt == 2:
                    raise
                await asyncio.sleep(1 + attempt)
        resp.raise_for_status()
        return resp.json()  # type: ignore[no-any-return]


def commit_sha() -> str:
    return uuid.uuid4().hex[:7] + uuid.uuid4().hex[:33]
