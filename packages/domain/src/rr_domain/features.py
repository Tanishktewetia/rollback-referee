"""Numbers computed in code before the model sees anything.

Per-revision error rates, sample counts, deploy timing and the shared-cause signal are
arithmetic, so they are done here, deterministically and tested. The model only
interprets them. The policy engine, the fallback report and the rule baseline read the
same ``Features``, so they can never disagree about a number.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

from rr_domain.schemas import RevisionHistory, RevisionSeries, TrafficTarget

BAD_MINUTE_ERROR_RATE = 0.02
BAD_MINUTE_MIN_REQUESTS = 10
BASELINE_MINUTES = 30
LOW_SAMPLE_REQUESTS = 50
SHARED_SPIKE_RATE = 0.02
SHARED_SPIKE_FACTOR = 3.0


@dataclass(frozen=True)
class WindowStats:
    revision: str
    window: str  # baseline | incident | post_change
    start: datetime
    end: datetime
    requests: int
    errors: int
    p95_ms_max: float | None
    minutes_with_data: int
    expected_minutes: int

    @property
    def error_rate(self) -> float | None:
        return self.errors / self.requests if self.requests else None

    def as_observations(self) -> dict[str, Any]:
        rate = self.error_rate
        return {
            "revision": self.revision,
            "window": self.window,
            "requests": self.requests,
            "errors_5xx": self.errors,
            "error_rate_pct": round(rate * 100, 2) if rate is not None else None,
            "latency_p95_ms_max": self.p95_ms_max,
            "minutes_with_data": self.minutes_with_data,
            "expected_minutes": self.expected_minutes,
        }


@dataclass
class Features:
    t0: datetime
    cutoff: datetime
    first_bad_minute: datetime
    baseline_start: datetime
    baseline_end: datetime
    incident_start: datetime
    incident_end: datetime
    newest_revision: str | None
    previous_revision: str | None
    current_traffic: list[TrafficTarget]
    last_traffic_shift_at: datetime | None
    minutes_from_shift_to_first_bad: float | None
    stats: list[WindowStats]
    spike_on_all_revisions: bool
    shared_spike_revisions: list[str]
    low_sample_revisions: list[str]
    data_gaps: list[str] = field(default_factory=list)
    telemetry_failures: list[str] = field(default_factory=list)
    env_changed_same_image: bool = False

    def stat(self, revision: str | None, window: str) -> WindowStats | None:
        for s in self.stats:
            if s.revision == revision and s.window == window:
                return s
        return None

    def rate(self, revision: str | None, window: str) -> float | None:
        s = self.stat(revision, window)
        return s.error_rate if s else None

    def requests(self, revision: str | None, window: str) -> int:
        s = self.stat(revision, window)
        return s.requests if s else 0

    def newest_vs_previous_ratio(self) -> float | None:
        """Suspect error rate divided by the previous revision's, same incident window."""
        new = self.rate(self.newest_revision, "incident")
        old = self.rate(self.previous_revision, "incident")
        if new is None or old is None:
            return None
        if old == 0:
            return float("inf") if new > 0 else None
        # Divide once. Dividing two already-rounded rates can turn an exact
        # fivefold change into 4.999999999999999 and flip the policy decision.
        suspect = self.stat(self.newest_revision, "incident")
        previous = self.stat(self.previous_revision, "incident")
        assert suspect is not None and previous is not None
        return (suspect.errors * previous.requests) / (previous.errors * suspect.requests)

    @property
    def telemetry_complete(self) -> bool:
        return not self.telemetry_failures and not self.data_gaps

    def to_json(self) -> dict[str, Any]:
        def enc(v: Any) -> Any:
            if isinstance(v, datetime):
                return v.isoformat()
            if isinstance(v, TrafficTarget):
                return v.model_dump()
            if isinstance(v, float) and v == float("inf"):
                return "inf"
            if isinstance(v, list):
                return [enc(x) for x in v]
            if isinstance(v, dict):
                return {k: enc(x) for k, x in v.items()}
            return v

        data = {k: enc(v) for k, v in asdict(self).items() if k != "stats"}
        data["stats"] = [s.as_observations() for s in self.stats]
        ratio = self.newest_vs_previous_ratio()
        data["newest_vs_previous_ratio"] = (
            "inf" if ratio == float("inf") else round(ratio, 2) if ratio is not None else None
        )
        return data


def _minute(dt: datetime) -> datetime:
    return dt.replace(second=0, microsecond=0)


def find_first_bad_minute(
    series: list[RevisionSeries], start: datetime, end: datetime, fallback: datetime
) -> datetime:
    """First minute in [start, end) where checkout as a whole crossed the error threshold."""
    by_minute: dict[datetime, list[int]] = {}
    for s in series:
        for p in s.points:
            if start <= p.start < end:
                agg = by_minute.setdefault(_minute(p.start), [0, 0])
                agg[0] += p.requests
                agg[1] += p.errors_5xx
    for minute in sorted(by_minute):
        req, err = by_minute[minute]
        if req >= BAD_MINUTE_MIN_REQUESTS and err / req >= BAD_MINUTE_ERROR_RATE:
            return minute
    return fallback  # no clear spike: anchor on the alert start


def window_stats(
    series: list[RevisionSeries], window: str, start: datetime, end: datetime
) -> list[WindowStats]:
    expected = max(1, int((end - start).total_seconds() // 60))
    out = []
    for s in series:
        pts = [p for p in s.points if start <= p.start < end]
        if not pts:
            continue
        p95 = [p.latency_p95_ms for p in pts if p.latency_p95_ms is not None]
        out.append(
            WindowStats(
                revision=s.revision,
                window=window,
                start=start,
                end=end,
                requests=sum(p.requests for p in pts),
                errors=sum(p.errors_5xx for p in pts),
                p95_ms_max=max(p95) if p95 else None,
                minutes_with_data=len({_minute(p.start) for p in pts}),
                expected_minutes=expected,
            )
        )
    return out


def _previous_revision(history: RevisionHistory, newest: str) -> str | None:
    """The revision that carried the most traffic right before ``newest`` got any."""
    before: list[TrafficTarget] | None = None
    for change in history.traffic_changes:
        if any(t.revision == newest and t.percent > 0 for t in change.traffic):
            break
        before = change.traffic
    if before:
        top = max(before, key=lambda t: t.percent)
        if top.revision != newest and top.percent > 0:
            return top.revision
    # No split from before the deploy (the live adapter only sees the current one). Only a
    # revision older than the suspect can be the one it replaced: a newer one, such as a
    # tag-only --no-traffic deploy, has never served production.
    created = {r.name: r.created_at for r in history.revisions}
    born = created.get(newest)
    older = {n for n, at in created.items() if n != newest and (born is None or at < born)}
    serving = [t for t in history.current_traffic if t.revision in older and t.percent > 0]
    if serving:
        # Still sharing traffic with the suspect: the one carrying the most of it.
        return max(serving, key=lambda t: t.percent).revision
    return max(older, key=lambda n: created[n]) if older else None


def _gaps(series: list[RevisionSeries], windows: list[tuple[str, datetime, datetime]]) -> list[str]:
    """Minutes where no revision reported anything. Checkout always has traffic, so a
    minute with no points at all is missing data, not a quiet minute."""
    seen = {_minute(p.start) for s in series for p in s.points}
    out = []
    for name, start, end in windows:
        expected = int((end - start).total_seconds() // 60)
        missing = sum(1 for i in range(expected) if start + timedelta(minutes=i) not in seen)
        if missing:
            out.append(f"{name} window: {missing} of {expected} minutes have no metric points")
    return out


def compute_features(
    *,
    t0: datetime,
    cutoff: datetime,
    series: list[RevisionSeries] | None,
    history: RevisionHistory | None,
    telemetry_failures: list[str] | None = None,
) -> Features:
    failures = list(telemetry_failures or [])
    t0m = _minute(t0)
    search_start = t0m - timedelta(minutes=BASELINE_MINUTES)
    series = series or []
    first_bad = find_first_bad_minute(series, search_start, cutoff, t0m) if series else t0m
    baseline_start = first_bad - timedelta(minutes=BASELINE_MINUTES)
    stats = window_stats(series, "baseline", baseline_start, first_bad) + window_stats(
        series, "incident", first_bad, cutoff
    )

    newest = previous = None
    shift_at: datetime | None = None
    traffic: list[TrafficTarget] = []
    env_changed = False
    if history is not None:
        traffic = history.current_traffic
        serving = {t.revision for t in traffic if t.percent > 0}
        candidates = [r for r in history.revisions if r.name in serving] or history.revisions
        if candidates:
            newest_info = max(candidates, key=lambda r: r.created_at)
            newest = newest_info.name
            previous = _previous_revision(history, newest)
            prev_info = next((r for r in history.revisions if r.name == previous), None)
            env_changed = bool(
                prev_info
                and prev_info.image == newest_info.image
                and prev_info.env_fingerprint != newest_info.env_fingerprint
            )
        shifts = [c.at for c in history.traffic_changes if c.at <= first_bad]
        shift_at = max(shifts) if shifts else None

    incident = [s for s in stats if s.window == "incident"]
    spiking = []
    for s in incident:
        base = next((b for b in stats if b.window == "baseline" and b.revision == s.revision), None)
        rate = s.error_rate or 0.0
        base_rate = base.error_rate if base and base.error_rate is not None else 0.0
        if (
            s.requests >= LOW_SAMPLE_REQUESTS
            and rate >= SHARED_SPIKE_RATE
            and (base_rate == 0 or rate >= SHARED_SPIKE_FACTOR * base_rate)
        ):
            spiking.append(s.revision)
    serving_in_incident = [s.revision for s in incident if s.requests >= LOW_SAMPLE_REQUESTS]
    spike_all = len(spiking) >= 2 and set(spiking) == set(serving_in_incident)

    low_sample = sorted(
        {r for r in (newest, previous) if r is not None}
        - {s.revision for s in incident if s.requests >= LOW_SAMPLE_REQUESTS}
    )
    # Minutes after the cutoff were never read, so they cannot be missing.
    gaps = _gaps(
        series,
        [("baseline", baseline_start, min(first_bad, cutoff)), ("incident", first_bad, cutoff)],
    )

    return Features(
        t0=t0m,
        cutoff=cutoff,
        first_bad_minute=first_bad,
        baseline_start=baseline_start,
        baseline_end=first_bad,
        incident_start=first_bad,
        incident_end=cutoff,
        newest_revision=newest,
        previous_revision=previous,
        current_traffic=traffic,
        last_traffic_shift_at=shift_at,
        minutes_from_shift_to_first_bad=(
            (first_bad - shift_at).total_seconds() / 60 if shift_at else None
        ),
        stats=stats,
        spike_on_all_revisions=spike_all,
        shared_spike_revisions=sorted(spiking),
        low_sample_revisions=low_sample,
        data_gaps=gaps,
        telemetry_failures=failures,
        env_changed_same_image=env_changed,
    )
