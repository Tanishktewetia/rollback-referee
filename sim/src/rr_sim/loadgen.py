"""Customer traffic: open-loop Poisson arrivals against every simulated service.

``python -m rr_sim.loadgen --cloud http://simcloud:8080``. Every few seconds it reads the
target list (path and requests per second) from the simulated region, so a scenario can
change a service's load at run time. Arrivals are open-loop: a slow service does not
slow the arrival rate down, the way real customers keep arriving. In-flight requests are
capped so a hung backend cannot exhaust the generator.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import random
import time
from dataclasses import dataclass, field

import httpx

SKUS = ["sku-tea", "sku-mug", "sku-kettle", "sku-filter", "sku-beans", "sku-grinder"]


@dataclass
class Stats:
    sent: int = 0
    ok: int = 0
    client_errors: int = 0
    server_errors: int = 0
    failed: int = 0
    dropped: int = 0
    latencies: list[float] = field(default_factory=list)

    def line(self) -> str:
        lat = sorted(self.latencies)
        p95 = lat[int(len(lat) * 0.95)] if lat else 0.0
        return (
            f"sent={self.sent} ok={self.ok} 5xx={self.server_errors} 4xx={self.client_errors} "
            f"failed={self.failed} dropped={self.dropped} p95_ms={p95:.0f}"
        )


def cart(rng: random.Random) -> dict[str, object]:
    return {
        "items": [
            {
                "sku": rng.choice(SKUS),
                "qty": rng.randint(1, 3),
                "price_cents": rng.randint(300, 9000),
            }
            for _ in range(rng.randint(1, 4))
        ]
    }


async def run(cloud: str, max_in_flight: int, report_every_s: float) -> None:
    rng = random.Random()  # noqa: S311 - synthetic load
    limits = httpx.Limits(max_connections=max_in_flight, max_keepalive_connections=max_in_flight)
    targets: dict[str, float] = {}
    stats = Stats()
    in_flight = asyncio.Semaphore(max_in_flight)
    tasks: set[asyncio.Task[None]] = set()

    async with httpx.AsyncClient(base_url=cloud, timeout=15.0, limits=limits) as http:

        async def refresh() -> None:
            while True:
                with contextlib.suppress(httpx.HTTPError, ValueError):
                    resp = await http.get("/control/targets")
                    if resp.status_code == 200:
                        targets.clear()
                        targets.update({t["path"]: float(t["rps"]) for t in resp.json()})
                await asyncio.sleep(3)

        async def one(path: str) -> None:
            started = time.perf_counter()
            try:
                resp = await http.post(path, json=cart(rng))
                code = resp.status_code
                if code < 400:
                    stats.ok += 1
                elif code < 500:
                    stats.client_errors += 1
                else:
                    stats.server_errors += 1
                stats.latencies.append((time.perf_counter() - started) * 1000)
            except httpx.HTTPError:
                stats.failed += 1
            finally:
                in_flight.release()

        async def arrivals(path: str) -> None:
            while True:
                rps = targets.get(path, 0.0)
                if rps <= 0:
                    await asyncio.sleep(1)
                    continue
                await asyncio.sleep(rng.expovariate(rps))
                if in_flight.locked():
                    stats.dropped += 1
                    continue
                await in_flight.acquire()
                stats.sent += 1
                task = asyncio.create_task(one(path))
                tasks.add(task)
                task.add_done_callback(tasks.discard)

        loops: dict[str, asyncio.Task[None]] = {}
        refresher = asyncio.create_task(refresh())
        last_report = time.monotonic()
        try:
            while True:
                for path in list(targets):
                    if path not in loops:
                        loops[path] = asyncio.create_task(arrivals(path))
                await asyncio.sleep(1)
                if time.monotonic() - last_report >= report_every_s:
                    print(f"loadgen targets={len(targets)} {stats.line()}", flush=True)
                    stats.latencies = stats.latencies[-5000:]
                    last_report = time.monotonic()
        finally:
            refresher.cancel()
            for t in loops.values():
                t.cancel()


def main() -> None:
    parser = argparse.ArgumentParser(prog="rr_sim.loadgen")
    parser.add_argument("--cloud", default="http://simcloud:8080")
    parser.add_argument("--max-in-flight", type=int, default=300)
    parser.add_argument("--report-every", type=float, default=30.0)
    args = parser.parse_args()
    asyncio.run(run(args.cloud, args.max_in_flight, args.report_every))


if __name__ == "__main__":
    main()
