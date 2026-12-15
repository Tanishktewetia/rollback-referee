"""Builders for test data shared across test packages."""

from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any

from rr_common.settings import Settings

PROJECT = "rr-staging"
REGION = "us-central1"


def settings_for(database_url: str, **overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "app_env": "test",
        "database_url": database_url,
        "auth_mode": "dev",
        "dev_jwt_secret": "test-secret-at-least-32-bytes-long",
        "internal_auth": "none",
        "model": "replay",
        "telemetry": "fixture",
        "run_admin": "fake",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]


def alert_body(
    key: str = "0.inc-1",
    state: str = "open",
    started: datetime | None = None,
    ended: datetime | None = None,
    service: str = "checkout",
    fixture: str | None = None,
) -> dict[str, Any]:
    labels = {"service_name": service, "location": REGION, "project_id": PROJECT}
    user_labels = {"symptom": "5xx_spike"}
    if fixture:
        user_labels["rr_fixture"] = fixture
    return {
        "version": "1.2",
        "incident": {
            "incident_id": key,
            "scoping_project_id": PROJECT,
            "resource": {"type": "cloud_run_revision", "labels": labels},
            "started_at": int(started.timestamp()) if started else 1764590400,
            "ended_at": int(ended.timestamp()) if ended else None,
            "state": state,
            "policy_name": "checkout 5xx ratio",
            "summary": "checkout 5xx ratio above 2% for 2 minutes",
            "severity": "Critical",
            "policy_user_labels": user_labels,
        },
    }


def push(body: dict[str, Any] | str, message_id: str) -> dict[str, Any]:
    raw = body if isinstance(body, str) else json.dumps(body)
    data = base64.b64encode(raw.encode()).decode()
    return {
        "message": {"data": data, "messageId": message_id},
        "subscription": "projects/p/subscriptions/alerts",
    }
