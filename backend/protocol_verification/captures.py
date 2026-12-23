"""Where a contract run records what the printer said, and when that recording is kept.

A run writes `captures/<vendor>-<time>.jsonl` (every message) and `-findings.json` as it goes. They are evidence for fixing a
failure, so a run that passes removes them; one that fails or is interrupted keeps them and prints where they are.
`THEMIS_VERIFY_CAPTURE=1`, or choosing a folder with `THEMIS_VERIFY_CAPTURE_DIR`, keeps them always; `=0` records nothing."""
from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pytest

DEFAULT_DIR = Path(__file__).parent / "captures"


@contextmanager
def recording(vendor: str, session: pytest.Session, default_dir: Path = DEFAULT_DIR) -> Iterator[tuple[Path | None, Path | None]]:
    """(capture, findings) paths for one contract module; (None, None) when capture is off. Close the files before leaving."""
    mode, chosen = os.environ.get("THEMIS_VERIFY_CAPTURE"), os.environ.get("THEMIS_VERIFY_CAPTURE_DIR")
    if mode == "0":
        yield None, None
        return
    folder = Path(chosen or default_dir)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    paths = folder / f"{vendor}-{stamp}.jsonl", folder / f"{vendor}-{stamp}-findings.json"
    failed_before = session.testsfailed
    finished = False
    try:
        yield paths
        finished = True
    finally:
        passed = finished and session.testsfailed == failed_before and session.exitstatus != pytest.ExitCode.INTERRUPTED
        if passed and not (chosen or mode == "1"):
            for path in paths:
                path.unlink(missing_ok=True)
            if not any(folder.iterdir()):
                folder.rmdir()
        else:
            print("\nkept: " + ", ".join(str(p) for p in paths if p.exists()))
