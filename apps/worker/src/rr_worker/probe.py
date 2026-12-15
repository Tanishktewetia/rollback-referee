"""The business probe as a Cloud Run Job: ``python -m rr_worker.probe``.

Cloud Scheduler runs it every minute while an incident is VERIFYING. It posts one test
order to checkout (the service URL, or a revision's tag URL with ``--tag``) and writes
one structured log line that ``GcpProbeResults`` reads back. Exit code 0 either way: a
failing probe is a result, not a job failure.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

import httpx

from rr_telemetry.probes import CheckoutProbe, probe_log_line, tag_url


async def main(service_url: str, tag: str | None, timeout_s: float) -> None:
    async with httpx.AsyncClient(timeout=timeout_s) as http:
        probe = CheckoutProbe(lambda t: tag_url(service_url, t) if t else service_url, http)
        result = await probe.run_once(tag)
    sys.stdout.write(probe_log_line(result) + "\n")


def cli() -> None:
    parser = argparse.ArgumentParser(prog="rr_worker.probe")
    parser.add_argument("--url", default=os.environ.get("CHECKOUT_URL", ""))
    parser.add_argument("--tag", default=None, help="revision tag, e.g. rr-00041")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()
    if not args.url:
        raise SystemExit("set CHECKOUT_URL or pass --url")
    asyncio.run(main(args.url, args.tag, args.timeout))


if __name__ == "__main__":
    cli()
