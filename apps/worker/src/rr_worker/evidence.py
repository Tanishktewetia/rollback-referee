"""Collect telemetry, compute features, and turn both into numbered evidence rows.

Steps 1-4 of an investigation, all in code:

1. The caller freezes ``cutoff_at = now - 3 min``. Cloud Run request metrics can take
   up to 180 s to appear, so reading up to "now" would show a false traffic drop.
2. Every read runs in parallel with its own timeout. A failed read becomes a
   ``telemetry_gap`` evidence row instead of failing the investigation: the model is
   told what is missing and should say so.
3. ``compute_features`` does the arithmetic.
4. Each row gets an ID ``ev-<kind>-<n>`` before the model is called, so every claim in
   the report can be checked against a stored row.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from rr_domain.features import Features, compute_features
from rr_domain.ports import RunbookPort, ServiceRef, TelemetryError, TelemetryPort
from rr_domain.sanitize import sanitize, sanitize_text
from rr_domain.schemas import (
    ErrorGroup,
    EvidenceItem,
    ProbeResult,
    RevisionHistory,
    RevisionSeries,
    Runbook,
    Symptom,
)

INGESTION_LAG = timedelta(minutes=3)
SERIES_LOOKBACK = timedelta(minutes=60)
HISTORY_LOOKBACK = timedelta(hours=24)
READ_TIMEOUT_S = 10.0


@dataclass
class Collected:
    """Everything one investigation read, plus the evidence rows built from it."""

    t0: datetime
    cutoff: datetime
    features: Features
    items: list[EvidenceItem]
    series: list[RevisionSeries] = field(default_factory=list)
    groups: list[ErrorGroup] = field(default_factory=list)
    history: RevisionHistory | None = None
    probes: list[ProbeResult] = field(default_factory=list)
    runbook: Runbook | None = None
    failures: list[str] = field(default_factory=list)

    def by_id(self) -> dict[str, EvidenceItem]:
        return {i.id: i for i in self.items}

    def ids_of_kind(self, kind: str) -> list[str]:
        return [i.id for i in self.items if i.kind == kind]

    def known_revisions(self) -> set[str]:
        names = {s.revision for s in self.series}
        if self.history:
            names |= {r.name for r in self.history.revisions}
        return names


async def _read[T](name: str, aw: Awaitable[T], failures: list[str]) -> T | None:
    try:
        return await asyncio.wait_for(aw, READ_TIMEOUT_S)
    except TimeoutError:
        failures.append(f"{name}: timed out after {READ_TIMEOUT_S:.0f}s")
    except TelemetryError as exc:
        failures.append(f"{name}: {exc}")
    return None


async def collect(
    telemetry: TelemetryPort,
    runbooks: RunbookPort,
    service: ServiceRef,
    *,
    t0: datetime,
    cutoff: datetime,
    symptom: Symptom = Symptom.FIVE_XX_SPIKE,
) -> Collected:
    failures: list[str] = []
    window_start = t0 - SERIES_LOOKBACK
    series, groups, history, probes = await asyncio.gather(
        _read("request_series", telemetry.request_series(service, window_start, cutoff), failures),
        _read(
            "error_groups",
            telemetry.error_groups(service, t0 - timedelta(minutes=30), cutoff, None),
            failures,
        ),
        _read(
            "revision_history",
            telemetry.revision_history(service, t0 - HISTORY_LOOKBACK, cutoff),
            failures,
        ),
        _read(
            "probe_results",
            telemetry.probe_results(service, t0 - timedelta(minutes=30), cutoff, None),
            failures,
        ),
    )
    runbook = runbooks.lookup(service.name, symptom)
    features = compute_features(
        t0=t0, cutoff=cutoff, series=series, history=history, telemetry_failures=failures
    )
    collected = Collected(
        t0=t0,
        cutoff=cutoff,
        features=features,
        items=[],
        series=series or [],
        groups=groups or [],
        history=history,
        probes=probes or [],
        runbook=runbook,
        failures=failures,
    )
    collected.items = build_items(collected, service)
    return collected


class _Numberer:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def next(self, kind: str) -> str:
        self.counts[kind] = self.counts.get(kind, 0) + 1
        return f"ev-{kind}-{self.counts[kind]}"


def _minutes(dt: datetime, t0: datetime) -> float:
    return round((dt - t0).total_seconds() / 60, 1)


def build_items(c: Collected, service: ServiceRef) -> list[EvidenceItem]:
    f = c.features
    n = _Numberer()
    loc = f"service {service.project}/{service.region}/{service.name}"
    items: list[EvidenceItem] = []

    for s in f.stats:
        series = next((x for x in c.series if x.revision == s.revision), None)
        points = [
            [_minutes(p.start, c.t0), p.requests, p.errors_5xx]
            for p in (series.points if series else [])
            if s.start <= p.start < s.end
        ]
        obs = s.as_observations() | {"points_minute_requests_errors": points}
        items.append(
            EvidenceItem(
                id=n.next("revision_metrics"),
                kind="revision_metrics",
                revision=s.revision,
                window_start=s.start,
                window_end=s.end,
                observations=obs,
                source_locator=f"{loc} metric checkout_requests by revision, {s.window} window",
            )
        )

    ratio = f.newest_vs_previous_ratio()
    incident_rates = {
        s.revision: s.as_observations()["error_rate_pct"] for s in f.stats if s.window == "incident"
    }
    items.append(
        EvidenceItem(
            id=n.next("cross_revision_errors"),
            kind="cross_revision_errors",
            window_start=f.incident_start,
            window_end=f.incident_end,
            observations={
                "errors_on_every_serving_revision": f.spike_on_all_revisions,
                "revisions_with_error_spike": f.shared_spike_revisions,
                "incident_error_rate_pct_by_revision": incident_rates,
                "newest_vs_previous_error_ratio": (
                    "inf" if ratio == float("inf") else round(ratio, 1) if ratio else None
                ),
            },
            source_locator=f"{loc} computed from revision_metrics rows",
        )
    )

    items.append(
        EvidenceItem(
            id=n.next("deploy_timing"),
            kind="deploy_timing",
            observations={
                "newest_revision": f.newest_revision,
                "previous_revision": f.previous_revision,
                "last_traffic_shift_at": (
                    f.last_traffic_shift_at.isoformat() if f.last_traffic_shift_at else None
                ),
                "minutes_before_alert_of_last_shift": (
                    _minutes(c.t0, f.last_traffic_shift_at) if f.last_traffic_shift_at else None
                ),
                "first_bad_minute": f.first_bad_minute.isoformat(),
                "minutes_from_shift_to_first_bad": f.minutes_from_shift_to_first_bad,
                "current_traffic_pct": {t.revision: t.percent for t in f.current_traffic},
                "same_image_but_env_changed": f.env_changed_same_image,
            },
            source_locator=f"{loc} revision history and traffic changes",
        )
    )

    if c.history is not None:
        items.append(
            EvidenceItem(
                id=n.next("revision_history"),
                kind="revision_history",
                observations={
                    "revisions": [
                        {
                            "name": r.name,
                            "created_minutes_before_alert": _minutes(c.t0, r.created_at),
                            "image": r.image,
                            "env_fingerprint": r.env_fingerprint,
                            "labels": r.labels,
                        }
                        for r in c.history.revisions
                    ],
                    "traffic_changes": [
                        {
                            "minutes_before_alert": _minutes(c.t0, ch.at),
                            "traffic_pct": {t.revision: t.percent for t in ch.traffic},
                        }
                        for ch in c.history.traffic_changes
                    ],
                    "etag": c.history.etag,
                },
                source_locator=f"{loc} Run Admin API v2 services.get and revisions.list",
            )
        )

    for g in c.groups[:10]:
        items.append(
            EvidenceItem(
                id=n.next("error_group"),
                kind="error_group",
                revision=g.revision,
                window_start=g.first_seen,
                window_end=c.cutoff,
                observations={
                    "fingerprint": sanitize_text(g.fingerprint),
                    "count": g.count,
                    "revision": g.revision,
                    "example": sanitize_text(g.example)[:300],
                    "first_seen_minutes_relative_to_alert": (
                        _minutes(g.first_seen, c.t0) if g.first_seen else None
                    ),
                },
                source_locator=f"{loc} Cloud Logging severity>=ERROR grouped by fingerprint",
            )
        )

    for revision in sorted({p.revision or "any" for p in c.probes}):
        runs = [p for p in c.probes if (p.revision or "any") == revision]
        streak = 0
        for p in reversed(runs):
            if not p.passed:
                break
            streak += 1
        items.append(
            EvidenceItem(
                id=n.next("probe_results"),
                kind="probe_results",
                revision=None if revision == "any" else revision,
                window_start=runs[0].at,
                window_end=runs[-1].at,
                observations={
                    "revision": revision,
                    "runs": len(runs),
                    "passes": sum(p.passed for p in runs),
                    "failures": sum(not p.passed for p in runs),
                    "consecutive_passes_at_end": streak,
                    "last_status_code": runs[-1].status_code,
                    "last_failure_detail": next(
                        (sanitize_text(p.detail) for p in reversed(runs) if not p.passed), None
                    ),
                },
                source_locator=f"{loc} synthetic POST /checkout probe log",
            )
        )

    if c.runbook is not None:
        items.append(
            EvidenceItem(
                id=n.next("runbook"),
                kind="runbook",
                observations={
                    "runbook_id": c.runbook.id,
                    "version": c.runbook.version,
                    "conditions": c.runbook.conditions,
                    "steps": c.runbook.steps,
                },
                source_locator=f"runbooks/{c.runbook.id}.md at git blob {c.runbook.version}",
            )
        )

    for problem in [*f.telemetry_failures, *f.data_gaps]:
        items.append(
            EvidenceItem(
                id=n.next("telemetry_gap"),
                kind="telemetry_gap",
                observations={"problem": sanitize_text(problem)},
                source_locator=f"{loc} collector",
            )
        )
    if c.runbook is None:
        items.append(
            EvidenceItem(
                id=n.next("telemetry_gap"),
                kind="telemetry_gap",
                observations={"problem": "no runbook for this service and symptom"},
                source_locator="runbooks/",
            )
        )
    return [i.model_copy(update={"observations": sanitize(i.observations)}) for i in items]


def evidence_sha256(item: EvidenceItem) -> str:
    body = json.dumps(item.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def compact_bundle(c: Collected) -> dict[str, Any]:
    """What goes into the prompt: every row, minus the per-minute points.

    The points are available through the get_metric_window tool.
    """
    rows = []
    for item in c.items:
        obs = {k: v for k, v in item.observations.items() if k != "points_minute_requests_errors"}
        rows.append({"id": item.id, "kind": item.kind, "observations": obs})
    return {
        "alert_started_at": c.t0.isoformat(),
        "data_cutoff_at": c.cutoff.isoformat(),
        "known_revisions": sorted(c.known_revisions()),
        "evidence": rows,
    }
