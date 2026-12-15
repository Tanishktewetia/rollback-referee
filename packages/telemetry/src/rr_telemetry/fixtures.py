"""Recorded incident bundles: the telemetry adapters used locally, in CI and in the eval.

A bundle is a directory under ``fixtures/``::

    alert.json          Cloud Monitoring notification (started_at is re-anchored on replay)
    telemetry.yaml      revisions, traffic history, per-revision traffic segments,
                        error groups, probes, and injected telemetry failures
    expected.yaml       the label and expected outcome. Never part of the model's input.
    model_outputs/      recorded model responses for MODEL=replay

All times in ``telemetry.yaml`` are minute offsets from the alert's start (``t0``), so a
bundle replays at any wall-clock time. ``post_change`` segments are offsets from the
moment the traffic change was applied, because that moment is only known at run time.
Expansion is deterministic: the same bundle always yields the same points.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from rr_domain.ports import ServiceRef, TelemetryError
from rr_domain.schemas import (
    ErrorGroup,
    MetricPoint,
    ProbeResult,
    RevisionHistory,
    RevisionInfo,
    RevisionSeries,
    TrafficChange,
    TrafficTarget,
)

# ---------------------------------------------------------------- bundle spec


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RevisionSpec(_Spec):
    name: str
    created_min: float
    image: str = "us-docker.pkg.dev/rr/checkout@sha256:0000"
    env_fingerprint: str = "env-a"
    labels: dict[str, str] = Field(default_factory=dict)


class TrafficChangeSpec(_Spec):
    at_min: float
    traffic: dict[str, int]


class SegmentSpec(_Spec):
    """A run of minutes [from_min, to_min) with constant load for one revision."""

    from_min: int = Field(alias="from")
    to_min: int = Field(alias="to")
    rpm: float
    error_rate: float = 0.0
    p95_ms: float = 180.0


class ErrorGroupSpec(_Spec):
    fingerprint: str
    revision: str | None = None
    count: int
    example: str
    first_seen_min: float = 0


class ProbeSpec(_Spec):
    revision: str | None = None
    from_min: int = Field(alias="from")
    to_min: int = Field(alias="to")
    passed: bool = True
    status_code: int = 200
    detail: str = ""


class GapSpec(_Spec):
    revision: str | None = None  # None = every revision
    from_min: int = Field(alias="from")
    to_min: int = Field(alias="to")


class FailureSpec(_Spec):
    error_groups: bool = False
    revision_history: bool = False
    probes: bool = False
    series: bool = False
    series_gaps: list[GapSpec] = Field(default_factory=list)


class PostChangeSpec(_Spec):
    series: dict[str, list[SegmentSpec]] = Field(default_factory=dict)
    probes: list[ProbeSpec] = Field(default_factory=list)
    error_groups: list[ErrorGroupSpec] = Field(default_factory=list)


class ConcurrentDeploySpec(_Spec):
    """Someone else deploys while the proposal waits: the fake Run Admin applies it."""

    at_min: float
    revision: RevisionSpec
    traffic: dict[str, int]


class TelemetrySpec(_Spec):
    service: str = "checkout"
    revisions: list[RevisionSpec]
    traffic_changes: list[TrafficChangeSpec]
    etag: str = "etag-1"
    series: dict[str, list[SegmentSpec]]
    error_groups: list[ErrorGroupSpec] = Field(default_factory=list)
    probes: list[ProbeSpec] = Field(default_factory=list)
    failures: FailureSpec = Field(default_factory=FailureSpec)
    post_change: PostChangeSpec = Field(default_factory=PostChangeSpec)
    concurrent_deploy: ConcurrentDeploySpec | None = None
    run_admin_timeout: bool = False  # the traffic update times out after succeeding


class ExpectedSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    family: str
    label: str  # the true cause
    expected_outcome: str  # eligible | blocked | escalate | insufficient_evidence | ...
    rollback_is_wrong: bool
    notes: str = ""
    expected_suspect: str | None = None
    expected_target: str | None = None
    expected_verification: str | None = None
    expected_block_reason_contains: str | None = None
    delivery: str | None = None  # duplicate | close_before_open | delayed_5m
    close_alert_at_min: int | None = None


@dataclass(frozen=True)
class Bundle:
    name: str
    path: Path
    alert: dict[str, Any]
    spec: TelemetrySpec
    expected: ExpectedSpec | None

    def model_output_path(self, prompt_version: str) -> Path:
        return self.path / "model_outputs" / f"{prompt_version}.json"


def load_bundle(fixtures_dir: str | Path, name: str) -> Bundle:
    root = Path(fixtures_dir) / name
    if not root.is_dir() or "/" in name or name.startswith("."):
        raise FileNotFoundError(f"no fixture bundle named {name!r} in {fixtures_dir}")
    spec = TelemetrySpec.model_validate(yaml.safe_load((root / "telemetry.yaml").read_text()))
    expected_path = root / "expected.yaml"
    expected = (
        ExpectedSpec.model_validate(yaml.safe_load(expected_path.read_text()))
        if expected_path.exists()
        else None
    )
    alert = json.loads((root / "alert.json").read_text())
    return Bundle(name=name, path=root, alert=alert, spec=spec, expected=expected)


def list_bundles(fixtures_dir: str | Path) -> list[str]:
    root = Path(fixtures_dir)
    return sorted(p.name for p in root.iterdir() if (p / "telemetry.yaml").exists())


# ---------------------------------------------------------------- adapter


def _jitter(seed: str, minute: int) -> float:
    """Deterministic noise in [-0.5, 0.5) so series aren't perfectly flat."""
    digest = hashlib.sha256(f"{seed}:{minute}".encode()).digest()
    return digest[0] / 256 - 0.5


class FixtureTelemetry:
    """``TelemetryPort`` over a bundle, anchored at ``t0`` (and ``applied_at`` if known)."""

    def __init__(self, bundle: Bundle, t0: datetime, applied_at: datetime | None = None):
        self.bundle = bundle
        self.spec = bundle.spec
        self.t0 = t0.replace(second=0, microsecond=0)
        self.applied_at = applied_at.replace(second=0, microsecond=0) if applied_at else None

    def at(self, minutes: float) -> datetime:
        return self.t0 + timedelta(minutes=minutes)

    def _minute_of(self, when: datetime) -> int:
        return int((when - self.t0).total_seconds() // 60)

    def _segments_at(self, revision: str, minute: int) -> SegmentSpec | None:
        """Pre-change segments, or post-change ones once the change is applied."""
        if self.applied_at is not None:
            applied_min = self._minute_of(self.applied_at)
            if minute >= applied_min:
                for seg in self.spec.post_change.series.get(revision, []):
                    if seg.from_min <= minute - applied_min < seg.to_min:
                        return seg
                return None
        for seg in self.spec.series.get(revision, []):
            if seg.from_min <= minute < seg.to_min:
                return seg
        return None

    def _gapped(self, revision: str, minute: int) -> bool:
        return any(
            (g.revision in (None, revision)) and g.from_min <= minute < g.to_min
            for g in self.spec.failures.series_gaps
        )

    async def request_series(
        self, service: ServiceRef, start: datetime, end: datetime
    ) -> list[RevisionSeries]:
        if self.spec.failures.series:
            raise TelemetryError("monitoring read failed: 503 from timeSeries.list (injected)")
        revisions = set(self.spec.series) | set(self.spec.post_change.series)
        out: list[RevisionSeries] = []
        first, last = self._minute_of(start), self._minute_of(end)
        for rev in sorted(revisions):
            points: list[MetricPoint] = []
            for m in range(first, last):
                seg = self._segments_at(rev, m)
                if seg is None or seg.rpm <= 0 or self._gapped(rev, m):
                    continue
                requests = max(0, round(seg.rpm * (1 + 0.1 * _jitter(rev, m))))
                errors = min(requests, round(requests * seg.error_rate + _jitter(rev + "e", m)))
                points.append(
                    MetricPoint(
                        start=self.at(m),
                        end=self.at(m + 1),
                        requests=requests,
                        errors_5xx=max(0, errors),
                        latency_p95_ms=round(seg.p95_ms * (1 + 0.05 * _jitter(rev + "l", m)), 1),
                    )
                )
            if points:
                out.append(RevisionSeries(revision=rev, points=points))
        return out

    async def error_groups(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ErrorGroup]:
        if self.spec.failures.error_groups:
            raise TelemetryError("logging read failed: permission denied (injected)")
        groups = list(self.spec.error_groups)
        offset = 0.0
        if self.applied_at is not None and start >= self.applied_at:
            groups = list(self.spec.post_change.error_groups)
            offset = (self.applied_at - self.t0).total_seconds() / 60
        out = []
        for g in groups:
            seen = self.at(g.first_seen_min + offset)
            if revision is not None and g.revision != revision:
                continue
            if not (seen < end):
                continue
            out.append(
                ErrorGroup(
                    fingerprint=g.fingerprint,
                    count=g.count,
                    revision=g.revision,
                    example=g.example,
                    first_seen=seen,
                )
            )
        return sorted(out, key=lambda e: -e.count)

    async def revision_history(
        self, service: ServiceRef, since: datetime, until: datetime
    ) -> RevisionHistory:
        if self.spec.failures.revision_history:
            raise TelemetryError("run admin read failed: deadline exceeded (injected)")
        revisions = [
            RevisionInfo(
                name=r.name,
                created_at=self.at(r.created_min),
                image=r.image,
                env_fingerprint=r.env_fingerprint,
                labels=r.labels,
            )
            for r in self.spec.revisions
            if self.at(r.created_min) <= until
        ]
        changes = [
            TrafficChange(
                at=self.at(c.at_min),
                traffic=[TrafficTarget(revision=k, percent=v) for k, v in c.traffic.items()],
            )
            for c in self.spec.traffic_changes
            if self.at(c.at_min) <= until
        ]
        current = changes[-1].traffic if changes else []
        return RevisionHistory(
            revisions=revisions,
            traffic_changes=[c for c in changes if c.at >= since],
            current_traffic=current,
            etag=self.spec.etag,
        )

    async def probe_results(
        self, service: ServiceRef, start: datetime, end: datetime, revision: str | None
    ) -> list[ProbeResult]:
        if self.spec.failures.probes:
            raise TelemetryError("probe results unavailable (injected)")
        out: list[ProbeResult] = []
        specs: list[tuple[ProbeSpec, datetime]] = [(p, self.t0) for p in self.spec.probes]
        if self.applied_at is not None:
            specs += [(p, self.applied_at) for p in self.spec.post_change.probes]
        for p, anchor in specs:
            if revision is not None and p.revision not in (None, revision):
                continue
            for m in range(p.from_min, p.to_min):
                at = anchor + timedelta(minutes=m)
                pre_change = anchor == self.t0 and self.applied_at is not None
                if pre_change and self.applied_at is not None and at >= self.applied_at:
                    continue  # after the change, only post_change probes exist
                if start <= at < end:
                    out.append(
                        ProbeResult(
                            at=at,
                            revision=p.revision,
                            passed=p.passed,
                            status_code=p.status_code,
                            order_id=f"ord_probe{m:04d}" if p.passed else None,
                            detail=p.detail,
                        )
                    )
        return sorted(out, key=lambda r: r.at)
