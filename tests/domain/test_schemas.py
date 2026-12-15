import base64
import json

import pytest
from pydantic import ValidationError

from rr_domain.schemas import (
    InvestigationReport,
    MonitoringAlert,
    Outcome,
    PubSubPush,
)

ALERT = {
    "version": "1.2",
    "incident": {
        "incident_id": "0.abc123",
        "scoping_project_id": "rr-staging",
        "resource": {
            "type": "cloud_run_revision",
            "labels": {"service_name": "checkout", "location": "us-central1"},
        },
        "started_at": 1765000000,
        "ended_at": None,
        "state": "OPEN",
        "policy_name": "checkout 5xx",
        "summary": "5xx ratio above 2%",
        "url": "https://console.cloud.google.com/monitoring/alerting/incidents/0.abc123",
        "new_field_google_added_later": {"x": 1},
    },
}


def test_alert_ignores_unknown_fields_and_normalises_state() -> None:
    alert = MonitoringAlert.model_validate(ALERT)
    assert alert.incident.state == "open"
    assert alert.started() is not None
    assert alert.ended() is None
    assert not alert.is_test


def test_pubsub_envelope_decodes() -> None:
    data = base64.b64encode(json.dumps(ALERT).encode()).decode()
    push = PubSubPush.model_validate(
        {"message": {"data": data, "messageId": "m-1"}, "subscription": "s"}
    )
    assert push.message.decoded()["incident"]["incident_id"] == "0.abc123"


@pytest.mark.parametrize("data", ["not base64!!", base64.b64encode(b"[1,2]").decode()])
def test_pubsub_rejects_garbage(data: str) -> None:
    push = PubSubPush.model_validate({"message": {"data": data, "messageId": "m-2"}})
    with pytest.raises(ValueError, match="m-2"):
        push.message.decoded()


def test_report_forbids_action_eligibility() -> None:
    with pytest.raises(ValidationError):
        InvestigationReport.model_validate(
            {"outcome": "likely_cause", "hypotheses": [], "action_eligibility": "eligible"}
        )


def test_report_statement_length_is_capped() -> None:
    with pytest.raises(ValidationError):
        InvestigationReport.model_validate(
            {
                "outcome": "likely_cause",
                "hypotheses": [{"cause": "unknown", "statement": "x" * 201, "confidence": "low"}],
            }
        )


def test_report_cited_ids() -> None:
    report = InvestigationReport.model_validate(
        {
            "outcome": "likely_cause",
            "hypotheses": [
                {
                    "cause": "revision_regression",
                    "statement": "s",
                    "supporting_evidence_ids": ["ev-a-1"],
                    "contradicting_evidence_ids": ["ev-b-1"],
                    "confidence": "high",
                }
            ],
        }
    )
    assert report.outcome is Outcome.LIKELY_CAUSE
    assert report.cited_ids() == {"ev-a-1", "ev-b-1"}
    assert report.top() is not None
