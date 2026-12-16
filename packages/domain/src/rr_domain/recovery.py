"""Recovery policy v1: an incident resolves only when three independent signals agree.

A pure function over 1-minute checkout windows (all revisions together) and business
probes observed after the change. It never reads the diagnosis, so a wrong diagnosis
can't talk its way into a pass.

Pass, all of:
- the last 3 consecutive 1-minute windows each have checkout 5xx under 1%
- at least 100 checkout requests across those 3 windows
- the business probe passed at least 3 times in a row
- every window starts after ``observe_from`` and ends at least 3 minutes before now
  (metric ingestion delay), and none of them is missing points
- each of those windows was read with the same counts at least a minute earlier. A
  minute with no 5xx has no 5xx point at all, so a 5xx point that arrives late looks
  exactly like a clean minute; only a second read can show it. Errors need no second
  read: a 5xx point that has arrived is real, and it blocks a pass in any window.

Until the deadline (10 minutes of observation after the 3-minute lag) the result is
``pending``. At the deadline it is ``telemetry_unavailable`` if reads failed, windows
are missing or the clean windows were never confirmed by a second read,
``inconclusive_low_traffic`` if fewer than 100 requests arrived, and ``recovery_failed``
otherwise. Not enough traffic is never a pass.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from itertools import takewhile
from typing import Any, Literal

from rr_domain.schemas import ProbeResult, RevisionSeries

RecoveryOutcome = Literal[
    "pending", "recovered", "recovery_failed", "inconclusive_low_traffic", "telemetry_unavailable"
]


@dataclass(frozen=True)
class RecoveryConfig:
    version: str = "v1"
    max_error_rate: float = 0.01
    windows: int = 3
    min_requests: int = 100
    min_probe_streak: int = 3
    ingestion_lag: timedelta = timedelta(minutes=3)
    observation: timedelta = timedelta(minutes=10)
    # How much older the read that confirms a window's counts must be.
    confirm_after: timedelta = timedelta(minutes=1)

    def deadline(self, observe_from: datetime) -> datetime:
        return observe_from + self.ingestion_lag + self.observation


RECOVERY_POLICIES: dict[str, RecoveryConfig] = {"v1": RecoveryConfig()}


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    requests: int
    errors: int
    missing: bool
    # When a read first returned exactly these counts for this minute.
    first_seen: datetime | None = None

    @property
    def error_rate(self) -> float | None:
        return self.errors / self.requests if self.requests else None

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["start"], d["end"] = self.start.isoformat(), self.end.isoformat()
        d["first_seen"] = self.first_seen.isoformat() if self.first_seen else None
        rate = self.error_rate
        d["error_rate_pct"] = round(rate * 100, 2) if rate is not None else None
        return d

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> Window:
        seen = d.get("first_seen")
        return cls(
            start=datetime.fromisoformat(d["start"]),
            end=datetime.fromisoformat(d["end"]),
            requests=int(d["requests"]),
            errors=int(d["errors"]),
            missing=bool(d["missing"]),
            first_seen=datetime.fromisoformat(seen) if seen else None,
        )

    def same_counts(self, other: Window) -> bool:
        return (self.requests, self.errors, self.missing) == (
            other.requests,
            other.errors,
            other.missing,
        )


@dataclass(frozen=True)
class RecoveryResult:
    outcome: RecoveryOutcome
    reasons: list[str]
    windows: list[Window] = field(default_factory=list)
    probe_streak: int = 0
    policy_version: str = "v1"

    @property
    def final(self) -> bool:
        return self.outcome != "pending"


def _ceil_minute(dt: datetime) -> datetime:
    floor = dt.replace(second=0, microsecond=0)
    return floor if floor == dt else floor + timedelta(minutes=1)


def build_windows(
    series: list[RevisionSeries], observe_from: datetime, now: datetime, lag: timedelta
) -> list[Window]:
    """Complete 1-minute windows in [ceil(observe_from), now - lag), all revisions summed."""
    start = _ceil_minute(observe_from)
    last_end = (now - lag).replace(second=0, microsecond=0)
    by_minute: dict[datetime, tuple[int, int]] = {}
    for s in series:
        for p in s.points:
            m = p.start.replace(second=0, microsecond=0)
            req, err = by_minute.get(m, (0, 0))
            by_minute[m] = (req + p.requests, err + p.errors_5xx)
    out: list[Window] = []
    m = start
    while m + timedelta(minutes=1) <= last_end:
        req, err = by_minute.get(m, (0, 0))
        out.append(Window(m, m + timedelta(minutes=1), req, err, missing=m not in by_minute))
        m += timedelta(minutes=1)
    return out


def stamp_first_seen(
    windows: list[Window], previous: Sequence[Window], now: datetime
) -> tuple[list[Window], list[str]]:
    """Carry ``first_seen`` over from the previous read where the counts match.

    Returns the stamped windows and one note per minute whose counts changed.
    """
    before = {w.start: w for w in previous}
    out: list[Window] = []
    changed: list[str] = []
    for w in windows:
        prior = before.get(w.start)
        seen = now
        if prior is not None and prior.same_counts(w):
            seen = prior.first_seen or now
        elif prior is not None:
            changed.append(
                f"{w.start:%H:%M} changed from {prior.requests} requests / {prior.errors} 5xx "
                f"to {w.requests} / {w.errors} between reads"
            )
        out.append(replace(w, first_seen=seen))
    return out, changed


def probe_streak(probes: list[ProbeResult], since: datetime) -> int:
    streak = 0
    for p in sorted((p for p in probes if p.at >= since), key=lambda p: p.at, reverse=True):
        if not p.passed:
            break
        streak += 1
    return streak


def _pct(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate * 100:.2f}%"


def evaluate_recovery(
    *,
    series: list[RevisionSeries] | None,
    probes: list[ProbeResult] | None,
    observe_from: datetime,
    now: datetime,
    telemetry_error: str | None = None,
    config: RecoveryConfig | None = None,
    previous: Sequence[Window] = (),
) -> RecoveryResult:
    """``previous`` is the last read's windows (with ``first_seen``), if any."""
    cfg = config or RECOVERY_POLICIES["v1"]
    deadline = cfg.deadline(observe_from)
    at_deadline = now >= deadline
    windows, changed = stamp_first_seen(
        build_windows(series or [], observe_from, now, cfg.ingestion_lag), previous, now
    )
    streak = probe_streak(probes or [], observe_from)
    last = windows[-cfg.windows :] if len(windows) >= cfg.windows else []
    requests = sum(w.requests for w in last)

    def result(outcome: RecoveryOutcome, reasons: list[str]) -> RecoveryResult:
        return RecoveryResult(outcome, reasons, windows, streak, cfg.version)

    checks: list[str] = []
    problems: list[str] = []
    if telemetry_error or series is None or probes is None:
        problems.append(f"telemetry unavailable: {telemetry_error or 'no data returned'}")
    if not last:
        problems.append(
            f"{len(windows)} complete windows so far (need {cfg.windows}, "
            f"each ending {int(cfg.ingestion_lag.total_seconds() // 60)} min before now)"
        )
    else:
        missing = [w for w in last if w.missing]
        high = [w for w in last if not w.missing and (w.error_rate or 0) >= cfg.max_error_rate]
        rates = ", ".join(_pct(w.error_rate) for w in last)
        if missing:
            problems.append(f"{len(missing)} of the last {cfg.windows} windows have no points")
        empty = [w for w in last if not w.missing and w.requests == 0]
        if empty:
            problems.append(f"{len(empty)} of the last {cfg.windows} windows have zero requests")
        if high:
            problems.append(
                f"5xx at or above {_pct(cfg.max_error_rate)} in {len(high)} of the last "
                f"{cfg.windows} windows ({rates})"
            )
        elif not empty and not missing:
            checks.append(f"last {cfg.windows} windows under {_pct(cfg.max_error_rate)} ({rates})")
        if requests < cfg.min_requests:
            problems.append(f"{requests} requests across them (need {cfg.min_requests})")
        else:
            checks.append(f"{requests} requests across them (need {cfg.min_requests})")
    if streak < cfg.min_probe_streak:
        problems.append(f"probe passed {streak} times in a row (need {cfg.min_probe_streak})")
    else:
        checks.append(f"probe passed {streak} times in a row (need {cfg.min_probe_streak})")

    if not problems:
        # The newest windows look clean. A pass needs that on windows a second read has
        # confirmed: the leading run of windows whose counts held for confirm_after.
        confirmed = list(
            takewhile(
                lambda w: w.first_seen is not None and now - w.first_seen >= cfg.confirm_after,
                windows,
            )
        )
        decisive = confirmed[-cfg.windows :] if len(confirmed) >= cfg.windows else []
        clean = [
            w
            for w in decisive
            if not w.missing and w.requests > 0 and (w.error_rate or 0) < cfg.max_error_rate
        ]
        decisive_requests = sum(w.requests for w in decisive)
        # A 5xx point that has arrived is real, confirmed or not.
        erroring = [
            w
            for w in windows[len(confirmed) :]
            if not w.missing and (w.error_rate or 0) >= cfg.max_error_rate
        ]
        if (
            decisive
            and not erroring
            and len(clean) == cfg.windows
            and decisive_requests >= cfg.min_requests
        ):
            rates = ", ".join(_pct(w.error_rate) for w in decisive)
            return result(
                "recovered",
                [
                    f"last {cfg.windows} confirmed windows under {_pct(cfg.max_error_rate)} "
                    f"({rates})",
                    f"{decisive_requests} requests across them (need {cfg.min_requests})",
                    checks[-1],
                ],
            )
        if erroring:
            problems.append(
                f"5xx at or above {_pct(cfg.max_error_rate)} in {len(erroring)} window"
                f"{'s' if len(erroring) > 1 else ''} not yet confirmed "
                f"({', '.join(f'{w.start:%H:%M}' for w in erroring)})"
            )
        else:
            problems.append(
                f"the last {cfg.windows} clean windows are not yet confirmed by a second read "
                f"{int(cfg.confirm_after.total_seconds())} s later"
            )
        if at_deadline:
            return result("telemetry_unavailable", [*problems, *changed])
    problems.extend(changed)
    if not at_deadline:
        return result("pending", problems)
    if telemetry_error or series is None or probes is None or not last:
        return result("telemetry_unavailable", problems)
    if any(w.missing for w in last):
        return result("telemetry_unavailable", problems)
    if requests < cfg.min_requests or any(w.requests == 0 for w in last):
        return result("inconclusive_low_traffic", ["cannot confirm recovery", *problems])
    return result("recovery_failed", problems)
