"""Post a fixture's alert to a running API, as Pub/Sub would.

    make replay FIXTURE=revision_regression_01            # API on localhost:8000
    uv run python -m rr_eval.replay shared_dependency_01 --api http://localhost:8000

The alert's start is set to now minus ``--started-ago`` minutes, so the incident's
telemetry (anchored at the alert start) already shows the failure when the worker
investigates. ``--duplicate`` sends the same message twice and a second notification.
"""

from __future__ import annotations

import argparse
import base64
import json
import time
import uuid
from pathlib import Path

import httpx


def envelope(body: dict[str, object], message_id: str) -> dict[str, object]:
    data = base64.b64encode(json.dumps(body).encode()).decode()
    return {"message": {"data": data, "messageId": message_id}, "subscription": "local-replay"}


def main() -> None:
    parser = argparse.ArgumentParser(prog="rr_eval.replay")
    parser.add_argument("fixture")
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--fixtures-dir", default="fixtures")
    parser.add_argument("--started-ago", type=float, default=5.0, help="minutes")
    parser.add_argument("--close", action="store_true", help="send a close notification")
    parser.add_argument("--duplicate", action="store_true")
    args = parser.parse_args()

    body = json.loads((Path(args.fixtures_dir) / args.fixture / "alert.json").read_text())
    run_id = uuid.uuid4().hex[:8]
    incident = body["incident"]
    incident["incident_id"] = f"{incident['incident_id']}-{run_id}"
    incident["started_at"] = int(time.time() - args.started_ago * 60)
    if args.close:
        incident["state"] = "closed"
        incident["ended_at"] = int(time.time())

    url = f"{args.api.rstrip('/')}/internal/alerts/pubsub"
    sends = [f"replay-{run_id}-1"]
    if args.duplicate:
        sends += [f"replay-{run_id}-1", f"replay-{run_id}-2"]
    with httpx.Client(timeout=10) as client:
        for message_id in sends:
            r = client.post(url, json=envelope(body, message_id))
            print(f"{message_id}: HTTP {r.status_code}")
            r.raise_for_status()
    print(f"provider incident key: {incident['incident_id']}")


if __name__ == "__main__":
    main()
