"""Where a stored key lives on disk in tests: `job-history:/` keys in the per-test job history store (conftest's
`_job_history_per_test`), the rest in the per-test library (BIZ-441)."""
from __future__ import annotations

from pathlib import Path

PREFIX = "job-history:/"


def on_disk(tmp_path: Path, key: str) -> Path:
    if key.startswith(PREFIX):
        return tmp_path / "job-history" / key[len(PREFIX):]
    return tmp_path / "library" / key
