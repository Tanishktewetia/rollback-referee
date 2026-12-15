"""Proposal snapshot and proposal_hash over canonical JSON.

The operator approves exactly what they saw: the hash covers the service, the traffic
before and after, the etag read at proposal time, the target, the evidence and the
policy version. The approval request must carry the same hash, so a proposal that
changed after the page loaded can't be approved by accident.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from rr_domain.schemas import TrafficTarget


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def traffic_json(traffic: list[TrafficTarget]) -> list[dict[str, Any]]:
    return sorted(
        ({"revision": t.revision, "percent": t.percent} for t in traffic),
        key=lambda t: t["revision"],
    )


def rollback_traffic(before: list[TrafficTarget], target: str) -> list[TrafficTarget]:
    """Every revision that served traffic goes to 0%; the target gets 100%."""
    names = {t.revision for t in before} | {target}
    return [TrafficTarget(revision=n, percent=100 if n == target else 0) for n in sorted(names)]


@dataclass(frozen=True)
class Proposal:
    service: str  # projects/<p>/locations/<r>/services/<name>
    investigation_id: str
    target_revision: str
    before_traffic: list[dict[str, Any]]
    after_traffic: list[dict[str, Any]]
    etag: str
    evidence_ids: list[str]
    policy_version: str
    expires_at: datetime

    def hash(self) -> str:
        return proposal_hash(
            service=self.service,
            investigation_id=self.investigation_id,
            before=self.before_traffic,
            after=self.after_traffic,
            etag=self.etag,
            target_revision=self.target_revision,
            evidence_ids=self.evidence_ids,
            policy_version=self.policy_version,
        )


def proposal_hash(
    *,
    service: str,
    investigation_id: str,
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
    etag: str,
    target_revision: str,
    evidence_ids: list[str],
    policy_version: str,
) -> str:
    # investigation_id keeps a rerun with identical evidence from colliding with the
    # proposal of an earlier attempt (evidence IDs are only unique per investigation).
    body = {
        "service": service,
        "investigation_id": investigation_id,
        "before": sorted(before, key=lambda t: t["revision"]),
        "after": sorted(after, key=lambda t: t["revision"]),
        "etag": etag,
        "target_revision": target_revision,
        "evidence_ids": sorted(evidence_ids),
        "policy_version": policy_version,
    }
    return hashlib.sha256(canonical_json(body).encode()).hexdigest()


def build_proposal(
    *,
    service: str,
    investigation_id: str,
    current_traffic: list[TrafficTarget],
    etag: str,
    target_revision: str,
    evidence_ids: list[str],
    policy_version: str,
    expires_at: datetime,
) -> Proposal:
    return Proposal(
        service=service,
        investigation_id=investigation_id,
        target_revision=target_revision,
        before_traffic=traffic_json(current_traffic),
        after_traffic=traffic_json(rollback_traffic(current_traffic, target_revision)),
        etag=etag,
        evidence_ids=sorted(set(evidence_ids)),
        policy_version=policy_version,
        expires_at=expires_at,
    )


def describe_change(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> str:
    """'checkout-00042-vop: 50% -> 0%, checkout-00041-kix: 50% -> 100%'."""
    b = {t["revision"]: t["percent"] for t in before}
    a = {t["revision"]: t["percent"] for t in after}
    parts = [
        f"{rev}: {b.get(rev, 0)}% -> {a.get(rev, 0)}%"
        for rev in sorted(set(a) | set(b), key=lambda r: (-b.get(r, 0), r))
        if b.get(rev, 0) != a.get(rev, 0)
    ]
    return ", ".join(parts)
