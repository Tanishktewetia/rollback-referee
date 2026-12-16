"""Redact secrets and personal data before anything is stored or shown to the model.

Two passes over any JSON-like value:

1. Key names: ``authorization``, ``cookie``, ``set-cookie``, ``password``, ``secret``,
   ``token``, ``api_key`` and anything starting with ``customer_`` lose their value.
2. String contents: Authorization and Cookie header text, bearer tokens, JWTs, Google
   API keys, ``key=value`` secrets (quoted or not, JSON-style too), emails and card-like
   digit runs are replaced in place, so a secret pasted into a log message is caught too.
   Percent-escapes are decoded first, so ``token%3D...`` and ``jane%40example.com`` are
   caught as well.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

REDACTED = "[REDACTED]"

_SECRET_KEYS = re.compile(
    r"^(authorization|proxy-authorization|cookie|set-cookie|x-api-key|api[_-]?key|"
    r"password|passwd|secret|client[_-]?secret|token|access[_-]?token|refresh[_-]?token|"
    r"id[_-]?token|private[_-]?key|customer_.*)$",
    re.IGNORECASE,
)

# Key names whose value is a secret when they appear as ``key=value`` or ``"key": value``
# inside text. A compound name such as client_secret or x-api-key counts too.
_TEXT_KEYS = (
    r"(?:[a-z0-9]+[_-])*(?:api[_ -]?key|token|secret|password|passwd)"
    r"|session(?:[_-]?id)?|sid|csrf[_-]?token"
)

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Header text: the whole value goes, whatever the scheme (Basic, Digest, a raw token).
    (
        re.compile(r"(?i)(\b(?:proxy-)?authorization[\"']?\s*[:=]\s*)[\"']?[^\r\n\"'}]+"),
        r"\1[REDACTED]",
    ),
    (re.compile(r"(?i)(\b(?:set-)?cookie[\"']?\s*[:=]\s*)[\"']?[^\r\n\"'}]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"), REDACTED),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}"), REDACTED),
    (re.compile(r"(?i)\b(sk|pk|rk)_(live|test)_[0-9a-z]{8,}"), REDACTED),
    (
        re.compile(
            rf"(?i)([\"']?\b(?:{_TEXT_KEYS})[\"']?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&\"'}}]+)"
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[EMAIL]"),
]

# 13-19 digits, optionally separated by spaces or dashes. Redacted only if the digits
# pass the Luhn check, so long numeric IDs and timestamps survive.
_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _card(match: re.Match[str]) -> str:
    digits = re.sub(r"[ -]", "", match.group(0))
    return "[CARD]" if _luhn_ok(digits) else match.group(0)


def sanitize_text(value: str) -> str:
    if "%" in value:
        value = unquote(value)  # invalid escapes such as "5%" are left as they are
    for pattern, replacement in _PATTERNS:
        value = pattern.sub(replacement, value)
    return _CARD.sub(_card, value)


def sanitize(value: Any) -> Any:
    """Return a redacted deep copy of ``value``."""
    if isinstance(value, dict):
        return {
            k: (REDACTED if isinstance(k, str) and _SECRET_KEYS.match(k) else sanitize(v))
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [sanitize(v) for v in value]
    if isinstance(value, str):
        return sanitize_text(value)
    return value
