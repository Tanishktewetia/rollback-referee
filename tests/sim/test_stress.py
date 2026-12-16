"""Checks for the high-traffic lab without launching any Docker load generators."""

from __future__ import annotations

import asyncio
import gzip
from pathlib import Path
from typing import Any

import pytest

from rr_sim import stress


def test_read_windows_merge_clients_exclude_setup_and_count_non_200(tmp_path: Path) -> None:
    paths = [tmp_path / f"{i}.gz" for i in range(2)]
    for i, path in enumerate(paths):
        with gzip.open(path, "wt") as f:
            f.write("scenario,metric_name,timestamp,metric_value,status\n")
            f.write(",http_req_duration,101,10000,200\n")
            f.write("viewers,http_reqs,101,1,200\n")
            f.write(f"viewers,http_req_duration,109,{i + 1},200\n")
            f.write(f"viewers,http_req_duration,110,30,{[500, 503][i]}\n")
            f.write(f"viewers,http_req_duration,111,40,{['', 302][i]}\n")
    a, b = stress.windows(paths, "viewers")
    assert (a.start, a.requests, a.p95(), a.errors) == (100, 2, 2, 0)
    assert (b.start, b.requests, b.errors, b.server_errors) == (110, 4, 4, 1)
    assert b.unavailable == b.transport_errors == 1
    with pytest.raises(FileNotFoundError):
        stress.windows([tmp_path / "missing.gz"], "viewers")


def test_p95_uses_nearest_rank() -> None:
    assert stress.p95_ms(list(range(1, 21))) == 19
    assert stress.p95_ms([1.0] * 94 + [500.0] * 6) == 500


@pytest.mark.parametrize("cancel_after", [1, 2])
async def test_cancel_restores_only_stopped_replicas(
    monkeypatch: pytest.MonkeyPatch, cancel_after: int
) -> None:
    calls: list[tuple[str, str]] = []

    def fake_docker(cmd: str, name: str) -> str:
        calls.append((cmd, name))
        return name

    async def interrupt(seconds: int) -> None:
        if len(calls) == cancel_after:
            raise asyncio.CancelledError

    monkeypatch.setattr(stress, "docker", fake_docker)
    monkeypatch.setattr(stress.asyncio, "sleep", interrupt)
    with pytest.raises(asyncio.CancelledError):
        await stress.replica_failover([])
    names = ["rr-sim-api-1", "rr-sim-worker-2"][:cancel_after]
    assert calls == [(cmd, name) for cmd in ("kill", "start") for name in names]


async def test_race_refuses_unrelated_proposals(monkeypatch: pytest.MonkeyPatch) -> None:
    async def login(self: stress.RefereeClient) -> None:
        pass

    async def detail(self: stress.RefereeClient, iid: str) -> dict[str, Any]:
        return {"service": {"project": "sim-race-other-01"}, "action": {"state": "PROPOSED"}}

    monkeypatch.setattr(stress.RefereeClient, "login", login)
    monkeypatch.setattr(stress.RefereeClient, "detail", detail)
    result = await stress.race(stress.LAB_EDGE, "", "", ["unrelated"], 4, 40, 30, "the-run")
    assert not result.passed and "outside this race" in result.notes[0]


async def test_soak_needs_memory_after_warmup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def wait(self: stress.Client) -> dict[str, Any]:
        return {"metrics": {"iterations": {"count": 1}}}

    def start(self: stress.ResourceSampler) -> None:
        self.samples = [stress.Sample(0, {}, {"rr-sim-api-1": 50}, 10, 0)]

    monkeypatch.setattr(stress, "restarts", lambda: {"rr-sim-api-1": (0, False)})
    monkeypatch.setattr(stress.ResourceSampler, "start", start)
    monkeypatch.setattr(stress.Client, "start", lambda self: None)
    monkeypatch.setattr(stress.Client, "wait", wait)
    monkeypatch.setattr(stress, "windows", lambda *_: [stress.Window(0, 2, durations=[1, 2])])
    result = await stress.soak("", 1, 2, "test")
    assert not result.passed and result.numbers["missing_memory_samples"] == ["rr-sim-api-1"]


async def test_saturate_does_not_credit_a_window_with_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def wait(self: stress.Client) -> dict[str, Any]:
        return {"metrics": {"iterations": {"count": 2000}}}

    async def recover(run_id: str, started: float) -> float:
        return 1.0

    def start(self: stress.ResourceSampler) -> None:
        self.samples = [stress.Sample(0, {}, {}, 10, 0)]

    monkeypatch.setattr(stress, "restarts", lambda: {"rr-sim-api-1": (0, False)})
    monkeypatch.setattr(stress.ResourceSampler, "start", start)
    monkeypatch.setattr(stress.Client, "start", lambda self: None)
    monkeypatch.setattr(stress.Client, "wait", wait)
    monkeypatch.setattr(stress, "_recover", recover)
    window = stress.Window(0, 2000, errors=1, durations=[1] * 2000)
    monkeypatch.setattr(stress, "windows", lambda *_: [window])
    assert not (await stress.saturate("", 1, 200, 10, 10, "test")).passed
    window.errors = 0
    assert (await stress.saturate("", 1, 200, 10, 10, "test")).passed


@pytest.mark.parametrize(
    ("count", "dropped", "errors", "slow", "expected"),
    [
        (12000, 0, 0, False, True),
        (12000, 1, 0, False, False),
        (12000, 0, 1, False, False),
        (11999, 0, 0, False, False),
        (12000, 0, 0, True, False),
    ],
)
async def test_constant_target_grades_every_arrival(
    monkeypatch: pytest.MonkeyPatch,
    count: int,
    dropped: int,
    errors: int,
    slow: bool,
    expected: bool,
) -> None:
    async def wait(self: stress.Client) -> dict[str, Any]:
        assert self.env["STEADY_RATE"] == 300
        assert self.env["STEADY_DURATION"] == "40s"
        return {
            "metrics": {"iterations": {"count": count}, "dropped_iterations": {"count": dropped}}
        }

    async def recover(run_id: str, started: float) -> float:
        return 1.0

    def start(self: stress.ResourceSampler) -> None:
        self.samples = [stress.Sample(0, {}, {}, 10, 0)]

    monkeypatch.setattr(stress, "restarts", lambda: {"rr-sim-api-1": (0, False)})
    monkeypatch.setattr(stress.ResourceSampler, "start", start)
    monkeypatch.setattr(stress.Client, "start", lambda self: None)
    monkeypatch.setattr(stress.Client, "wait", wait)
    monkeypatch.setattr(stress, "_recover", recover)
    wins = [stress.Window(i * 10, count, durations=[1.0] * count) for i in range(4)]
    wins[-1].errors = errors
    if slow:
        wins[-1].durations = [900.0] * count
    monkeypatch.setattr(stress, "windows", lambda *_: wins)
    result = await stress.saturate("", 4, 1200, 240, 40, "test", steady=True)
    assert result.name == "target"
    assert result.passed is expected
