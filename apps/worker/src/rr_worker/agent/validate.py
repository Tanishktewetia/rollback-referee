"""Check a model report against the evidence it was given.

Schema validation alone isn't enough: a well-formed report can still cite an evidence
ID that doesn't exist, name a revision that isn't there, or quote a number nobody
measured. Each of those counts as an unsupported claim. The count before any repair is
stored on the investigation; a report is accepted only with zero.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from rr_domain.schemas import InvestigationReport, Outcome
from rr_worker.evidence import Collected

_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w])")
_EVIDENCE_ID = re.compile(r"\bev-[a-z_]+-\d+\b")
_REVISION_LIKE = re.compile(r"\b[a-z][a-z0-9-]*-\d{5}-[a-z0-9]+\b")
_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T[\d:.]+(?:Z|[+-]\d{2}:\d{2})?")


@dataclass
class Validation:
    report: InvestigationReport | None
    errors: list[str] = field(default_factory=list)
    unsupported_claims: int = 0

    @property
    def ok(self) -> bool:
        return self.report is not None and not self.errors


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


def _numbers_in(value: Any, out: list[float]) -> None:
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, int | float):
        if not math.isinf(value):
            out.append(float(value))
    elif isinstance(value, str):
        for m in _NUMBER.findall(_ISO_TIME.sub(" ", value)):
            out.append(float(m))
    elif isinstance(value, dict):
        for v in value.values():
            _numbers_in(v, out)
    elif isinstance(value, list):
        for v in value:
            _numbers_in(v, out)


def _matches(n: float, values: list[float]) -> bool:
    for v in values:
        if abs(n - v) <= max(0.051, 0.005 * abs(v)):
            return True
        if float(round(v)) == n:
            return True
    return False


def statement_numbers(statement: str, known_revisions: set[str]) -> list[float]:
    text = _EVIDENCE_ID.sub(" ", statement)
    for rev in sorted(known_revisions, key=len, reverse=True):
        text = text.replace(rev, " ")
    text = _REVISION_LIKE.sub(" ", text)
    return [float(m) for m in _NUMBER.findall(text)]


def validate_report(text: str, collected: Collected) -> Validation:
    try:
        data = json.loads(_strip_fences(text))
    except json.JSONDecodeError as exc:
        return Validation(None, [f"output is not JSON: {exc.msg}"], 1)
    try:
        report = InvestigationReport.model_validate(data)
    except ValidationError as exc:
        schema_errors = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:8]]
        return Validation(None, schema_errors, 1)

    errors: list[str] = []
    unsupported = 0
    rows = collected.by_id()
    revisions = collected.known_revisions()

    if report.outcome is not Outcome.NO_INCIDENT and len(report.hypotheses) < 2:
        errors.append("give at least two hypotheses")
    if report.outcome is Outcome.LIKELY_CAUSE and not report.hypotheses:
        errors.append("likely_cause needs a hypothesis")

    if report.suspect_revision is not None and report.suspect_revision not in revisions:
        errors.append(f"suspect_revision {report.suspect_revision!r} is not a known revision")
        unsupported += 1

    for i, h in enumerate(report.hypotheses):
        cited = [*h.supporting_evidence_ids, *h.contradicting_evidence_ids]
        for eid in cited:
            if eid not in rows:
                errors.append(f"hypotheses[{i}] cites {eid}, which is not in the evidence")
                unsupported += 1
        for rev in _REVISION_LIKE.findall(h.statement):
            if rev not in revisions:
                errors.append(f"hypotheses[{i}] names unknown revision {rev!r}")
                unsupported += 1
        values: list[float] = []
        for eid in cited:
            if eid in rows:
                _numbers_in(rows[eid].observations, values)
        for n in statement_numbers(h.statement, revisions):
            if not _matches(n, values):
                errors.append(
                    f"hypotheses[{i}] states {n:g}, which is not in the evidence it cites"
                )
                unsupported += 1

    if errors:
        return Validation(report, errors, unsupported)
    return Validation(report, [], 0)
