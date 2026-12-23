"""One temp folder per test run, removed when the run ends.

Everything a run writes lands inside `<system temp>/themis-tests-*`: `tmp_path`, `tempfile.*` (tests, app code and the
subprocesses they start) and the Themis data dir, so a local run neither fills the temp folder nor touches the developer's own
`<repo>/data`. The process that made the folder removes it; xdist workers and nested pytest runs inherit it through
`THEMIS_TEST_RUN_DIR` and never do. `THEMIS_TEST_KEEP=1` keeps it (its path is printed) for looking at what a test wrote.

A killed run can't clean up after itself. Its lock dies with it, so the next run removes the folder it left."""
from __future__ import annotations

import atexit
import os
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path
from typing import IO

PREFIX = "themis-tests-"
ENV = "THEMIS_TEST_RUN_DIR"
_LOCK = "run.lock"

_owned: tuple[Path, IO[str]] | None = None      # (folder, its held lock) in the process that made it


def _try_lock(fh: IO[str]) -> bool:
    """An exclusive lock the OS drops when the process ends, however it ends."""
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def remove_tree(path: Path, attempts: int = 10) -> bool:
    """Delete `path`; False if something is still there. Retries, because Windows refuses to delete a file that a closing
    process still holds, and clears the read-only flag, which it refuses too."""
    def writable_then_retry(func, name, _exc):
        try:
            os.chmod(name, stat.S_IWRITE | stat.S_IREAD | (stat.S_IEXEC if os.path.isdir(name) else 0))
            func(name)
        except OSError:
            pass
    for attempt in range(attempts):
        if attempt:
            time.sleep(0.2)
        shutil.rmtree(path, onerror=writable_then_retry)
        if not path.exists():
            return True
    return False


def sweep_abandoned(temp_root: Path) -> list[Path]:
    """Remove the folders of runs that were killed. A folder whose lock is held is a run in progress; one without a lock file
    is not certainly ours (or is just being made), so it stays."""
    removed = []
    for folder in temp_root.glob(f"{PREFIX}*"):
        try:
            with open(folder / _LOCK, "r+", encoding="utf-8") as fh:
                abandoned = _try_lock(fh)
        except OSError:
            continue
        if abandoned and remove_tree(folder, attempts=1):
            removed.append(folder)
    return removed


def enter() -> Path:
    """Make (or, in a worker or a nested run, join) the run's folder and point temp files and Themis's data at it.
    Call before importing `app`: `app.database` creates the data dir on import."""
    global _owned
    inherited = os.environ.get(ENV)
    if inherited and Path(inherited).is_dir():
        root = Path(inherited)
    else:
        sweep_abandoned(Path(tempfile.gettempdir()))
        root = Path(tempfile.mkdtemp(prefix=PREFIX))
        lock = open(root / _LOCK, "w", encoding="utf-8")
        _try_lock(lock)
        _owned = (root, lock)
        os.environ[ENV] = str(root)
        atexit.register(leave)                  # a crash before pytest_unconfigure; registered first, so it runs last
    temp, data = root / "tmp", root / "data"
    temp.mkdir(exist_ok=True)
    data.mkdir(exist_ok=True)
    for name in ("TMPDIR", "TEMP", "TMP"):
        os.environ[name] = str(temp)
    os.environ.pop("PYTEST_DEBUG_TEMPROOT", None)
    tempfile.tempdir = str(temp)                # the cached answer, if something already asked
    os.environ["THEMIS_DATA_DIR"] = str(data)   # never the developer's real one, even when their shell sets it
    os.environ.pop("THEMIS_LIBRARY_DIR", None)
    return root


def leave() -> str | None:
    """Remove the folder if this process made it. Returns a line for the user when it is still there."""
    global _owned
    if _owned is None:
        return None
    (root, lock), _owned = _owned, None
    lock.close()
    os.environ.pop(ENV, None)
    if os.environ.get("THEMIS_TEST_KEEP") == "1":
        os.unlink(root / _LOCK)                 # no lock file: the next run's sweep leaves it alone too
        return f"kept this run's files (THEMIS_TEST_KEEP=1): {root}"
    if remove_tree(root):
        return None
    return f"could not remove this run's files, something still has them open: {root}"
