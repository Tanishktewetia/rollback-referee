"""Runbooks are Markdown files with YAML front matter under ``runbooks/``.

The version recorded on every investigation is the file's git blob SHA, computed the
same way ``git hash-object`` does, so it matches the commit that shipped the runbook
without needing git at run time.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import frontmatter

from rr_domain.schemas import Runbook, Symptom


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\x00" % len(data) + data, usedforsecurity=False).hexdigest()


class FileRunbooks:
    def __init__(self, directory: str | Path):
        self.directory = Path(directory)

    def lookup(self, service: str, symptom: Symptom) -> Runbook | None:
        for path in sorted(self.directory.glob("*.md")):
            raw = path.read_bytes()
            post = frontmatter.loads(raw.decode())
            meta: dict[str, Any] = dict(post.metadata)
            if meta.get("service") != service or meta.get("symptom") != symptom.value:
                continue
            return Runbook(
                id=str(meta.get("id", path.stem)),
                service=service,
                symptom=symptom,
                version=git_blob_sha(raw),
                conditions=[str(c) for c in meta.get("conditions", [])],
                steps=[str(s) for s in meta.get("steps", [])],
            )
        return None
