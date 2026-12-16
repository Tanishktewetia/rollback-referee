"""Cloud Run Admin API v2: revision history (read) and traffic updates (write).

``GcpRunAdmin`` implements ``TelemetryPort.revision_history`` and all of ``RunAdminPort``.

Known limitations (not verifiable without a GCP project):

- Cloud Run keeps no traffic history. ``revision_history`` returns a single
  ``TrafficChange`` stamped with ``service.update_time`` and the current traffic. Any
  service update (an env var edit, say) moves ``update_time``, so it is only an upper
  bound on when traffic last changed. Cloud Audit Logs are the production source.
- ``update_traffic`` sends the whole service fetched just before (UpdateService replaces
  the spec) with only ``traffic`` changed and the etag it was fetched with. The etag is
  compared client-side first, and the server enforces it again on write; a rejection
  there arrives as ``Aborted``/``FailedPrecondition`` and becomes ``EtagMismatch``.
- A timeout leaves the write's effect unknown: it raises ``RunAdminTimeout`` and the
  caller must reconcile by reading the service again.
- Operation names are the long-running operation names (``projects/.../operations/...``)
  and are polled through ``ServicesAsyncClient.get_operation``.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from datetime import datetime
from typing import Any

from google.api_core import exceptions as gexc
from google.auth import exceptions as auth_exc
from google.cloud import run_v2

from rr_domain.ports import (
    EtagMismatch,
    Operation,
    RunAdminError,
    RunAdminTimeout,
    ServiceRef,
)
from rr_domain.schemas import (
    RevisionHistory,
    RevisionInfo,
    ServiceSnapshot,
    TrafficChange,
    TrafficTarget,
)
from rr_telemetry.monitoring import telemetry_error, to_utc

_ALLOCATION = run_v2.TrafficTargetAllocationType
_ETAG_ERRORS = (gexc.Aborted, gexc.FailedPrecondition, gexc.Conflict, gexc.PreconditionFailed)
_TIMEOUT_ERRORS = (gexc.DeadlineExceeded, gexc.ServiceUnavailable, gexc.RetryError, TimeoutError)
# What a transport or a malformed response raises outside google.api_core's own errors: a
# socket error, an undecodable or unexpected payload. The port allows only its own errors.
_RAW_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError)


def service_name(service: ServiceRef) -> str:
    return f"projects/{service.project}/locations/{service.region}/services/{service.name}"


def short_name(resource_name: str) -> str:
    return resource_name.rsplit("/", 1)[-1]


def env_fingerprint(revision: Any) -> str:
    """Hash of env var names plus values-or-secret-refs, truncated to 12 hex chars.

    Only the digest leaves this function; plain values and secret refs are never stored.
    """
    items: list[str] = []
    for container in revision.containers:
        for env in container.env:
            ref = env.value_source.secret_key_ref
            token = f"secret:{ref.secret}@{ref.version}" if ref.secret else f"value:{env.value}"
            items.append(f"{env.name}={token}")
    return hashlib.sha256("\n".join(sorted(items)).encode()).hexdigest()[:12]


def revision_info(revision: Any) -> RevisionInfo:
    containers = list(revision.containers)
    return RevisionInfo(
        name=short_name(revision.name),
        created_at=to_utc(revision.create_time),
        image=containers[0].image if containers else "",
        env_fingerprint=env_fingerprint(revision),
        labels=dict(revision.labels),
    )


def current_traffic(service: Any) -> list[TrafficTarget]:
    """Actual traffic (``traffic_statuses``), LATEST resolved to the latest ready revision."""
    percents: dict[str, int] = {}
    for status in service.traffic_statuses:
        if status.type_ == _ALLOCATION.TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST:
            revision = short_name(service.latest_ready_revision)
        else:
            revision = short_name(status.revision)
        if revision and status.percent > 0:
            percents[revision] = percents.get(revision, 0) + int(status.percent)
    return [TrafficTarget(revision=r, percent=p) for r, p in percents.items()]


class GcpRunAdmin:
    def __init__(
        self,
        services_client: Any | None = None,
        revisions_client: Any | None = None,
        *,
        timeout_s: float = 30.0,
        poll_interval_s: float = 2.0,
    ) -> None:
        self._services = services_client
        self._revisions = revisions_client
        self._timeout_s = timeout_s
        self._poll_interval_s = poll_interval_s

    def _services_client(self) -> Any:
        if self._services is None:
            self._services = run_v2.ServicesAsyncClient()
        return self._services

    def _revisions_client(self) -> Any:
        if self._revisions is None:
            self._revisions = run_v2.RevisionsAsyncClient()
        return self._revisions

    # ------------------------------------------------------------------ reads

    async def _fetch(self, service: ServiceRef) -> tuple[Any, list[RevisionInfo]]:
        name = service_name(service)
        svc = await asyncio.wait_for(
            self._services_client().get_service(request={"name": name}), self._timeout_s
        )

        async def _list() -> list[RevisionInfo]:
            pager = await self._revisions_client().list_revisions(request={"parent": name})
            return [revision_info(r) async for r in pager]

        revisions = await asyncio.wait_for(_list(), self._timeout_s)
        return svc, sorted(revisions, key=lambda r: r.created_at)

    async def revision_history(
        self, service: ServiceRef, since: datetime, until: datetime
    ) -> RevisionHistory:
        """Revisions created up to ``until`` and the current traffic (see module note)."""
        try:
            svc, revisions = await self._fetch(service)
        except (gexc.GoogleAPIError, auth_exc.GoogleAuthError, TimeoutError) as exc:
            raise telemetry_error("run admin read failed", exc) from exc
        traffic = current_traffic(svc)
        updated = to_utc(svc.update_time)
        changes = [TrafficChange(at=updated, traffic=traffic)] if updated <= until else []
        return RevisionHistory(
            revisions=[r for r in revisions if r.created_at <= until],
            traffic_changes=changes,
            current_traffic=traffic,
            etag=svc.etag,
        )

    async def get_service(self, service: ServiceRef) -> ServiceSnapshot:
        try:
            svc, revisions = await self._fetch(service)
            return ServiceSnapshot(
                name=short_name(svc.name),
                etag=svc.etag,
                generation=int(svc.generation),
                traffic=current_traffic(svc),
                revisions=revisions,
            )
        except _TIMEOUT_ERRORS as exc:
            raise RunAdminTimeout("get_service timed out") from exc
        except (gexc.GoogleAPIError, auth_exc.GoogleAuthError) as exc:
            raise RunAdminError(str(telemetry_error("get_service failed", exc))) from exc
        except _RAW_ERRORS as exc:
            raise RunAdminError(f"get_service failed: {type(exc).__name__}") from exc

    # ----------------------------------------------------------------- writes

    async def update_traffic(
        self, service: ServiceRef, traffic: list[TrafficTarget], etag: str
    ) -> Operation:
        """Start the traffic update; fail with ``EtagMismatch`` if the service moved on."""
        name = service_name(service)
        try:
            svc = await asyncio.wait_for(
                self._services_client().get_service(request={"name": name}), self._timeout_s
            )
            if svc.etag != etag:
                raise EtagMismatch("service changed since the snapshot (etag differs)")
            svc.traffic = [
                run_v2.TrafficTarget(
                    type_=_ALLOCATION.TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION,
                    revision=t.revision,
                    percent=t.percent,
                )
                for t in traffic
            ]
            svc.etag = etag
            lro = await asyncio.wait_for(
                self._services_client().update_service(
                    request=run_v2.UpdateServiceRequest(service=svc)
                ),
                self._timeout_s,
            )
            return Operation(name=str(lro.operation.name), done=False)
        except EtagMismatch:
            raise
        except _ETAG_ERRORS as exc:
            raise EtagMismatch("service changed since the snapshot (write rejected)") from exc
        except (*_TIMEOUT_ERRORS, gexc.ServerError, ConnectionError) as exc:
            # A 5xx or lost response can follow a successful write (ADR 0008).
            raise RunAdminTimeout(f"update_traffic: {type(exc).__name__}; effect unknown") from exc
        except (gexc.GoogleAPIError, auth_exc.GoogleAuthError) as exc:
            raise RunAdminError(str(telemetry_error("update_traffic failed", exc))) from exc
        except _RAW_ERRORS as exc:
            # The request may have been sent; only a reconcile can tell.
            raise RunAdminTimeout(f"update_traffic: {type(exc).__name__}; effect unknown") from exc

    async def get_operation(self, name: str) -> Operation:
        try:
            op = await asyncio.wait_for(
                self._services_client().get_operation(request={"name": name}), self._timeout_s
            )
        except _TIMEOUT_ERRORS as exc:
            raise RunAdminTimeout("get_operation timed out") from exc
        except (gexc.GoogleAPIError, auth_exc.GoogleAuthError) as exc:
            raise RunAdminError(str(telemetry_error("get_operation failed", exc))) from exc
        except _RAW_ERRORS as exc:
            raise RunAdminError(f"get_operation failed: {type(exc).__name__}") from exc
        try:
            error: str | None = None
            if op.error.code or op.error.message:
                error = op.error.message or f"operation failed with code {op.error.code}"
            return Operation(name=op.name or name, done=bool(op.done), error=error)
        except _RAW_ERRORS as exc:
            raise RunAdminError(
                f"get_operation: unreadable operation ({type(exc).__name__})"
            ) from exc

    async def wait_operation(self, name: str, timeout_s: float) -> Operation:
        deadline = time.monotonic() + timeout_s
        while True:
            op = await self.get_operation(name)
            if op.done:
                return op
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RunAdminTimeout(f"operation {short_name(name)} not done after {timeout_s}s")
            await asyncio.sleep(min(self._poll_interval_s, remaining))


__all__ = ["GcpRunAdmin", "env_fingerprint", "service_name", "short_name"]
