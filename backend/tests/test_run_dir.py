"""A test run leaves nothing behind (tests/run_dir.py): what it writes is in one folder, and the run removes it."""
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from app.config import JOB_HISTORY_README, get_filecache_dir, get_job_history_dir, get_library_dir
from tests import run_dir

BACKEND = Path(__file__).resolve().parents[1]

# A stand-in suite that writes everywhere a real test does: tempfile, the data dir, tmp_path, a read-only file.
LEAKY = '''
import os, stat, tempfile
from pathlib import Path
from tests import run_dir
run_dir.enter()

def test_leaks(tmp_path):
    (Path(tempfile.mkdtemp()) / "a.gcode").write_text("x")
    tempfile.NamedTemporaryFile(delete=False).close()
    (tmp_path / "b").write_text("x")
    data = Path(os.environ["THEMIS_DATA_DIR"]) / "library"
    data.mkdir()
    locked = data / "c.3mf"
    locked.write_text("x")
    locked.chmod(stat.S_IREAD)
    print("RUNDIR", os.environ["THEMIS_TEST_RUN_DIR"])
    {body}
'''


def _fresh_env(temp: Path, **extra) -> dict[str, str]:
    """The environment of a run started by hand: no enclosing run to join, `temp` as the system temp folder."""
    env = {k: v for k, v in os.environ.items() if k not in (run_dir.ENV, "THEMIS_TEST_KEEP", "THEMIS_DATA_DIR")}
    return {**env, "TMPDIR": str(temp), "TEMP": str(temp), "TMP": str(temp), "PYTHONPATH": str(BACKEND), **extra}


def _suite(tmp_path: Path, body: str = "pass") -> tuple[Path, Path]:
    """(folder of a leaky suite whose conftest owns a run, an empty folder to act as the system temp)."""
    suite, temp = tmp_path / "suite", tmp_path / "systemp"
    suite.mkdir()
    temp.mkdir()
    (suite / "pytest.ini").write_text("[pytest]\n")
    (suite / "conftest.py").write_text("from tests import run_dir\nrun_dir.enter()\n"
                                       "def pytest_unconfigure(config):\n    print(run_dir.leave() or '')\n")
    (suite / "test_leaky.py").write_text(LEAKY.replace("{body}", body))
    return suite, temp


def _cmd(*args: str) -> list[str]:
    return [sys.executable, "-m", "pytest", "-q", "-s", "-p", "no:cacheprovider", "-p", "no:randomly", *args]


@pytest.mark.parametrize("args", [(), ("-n", "2")], ids=["one process", "xdist"])
@pytest.mark.parametrize("body, code", [("pass", 0), ("assert False", 1)], ids=["passing", "failing"])
def test_a_run_leaves_the_temp_folder_empty(tmp_path, args, body, code):
    suite, temp = _suite(tmp_path, body)
    real_data = tmp_path / "my-data"                                  # a developer's own data dir, set in their shell
    real_data.mkdir()
    run = subprocess.run(_cmd(*args), cwd=suite, env=_fresh_env(temp, THEMIS_DATA_DIR=str(real_data)),
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == code, run.stdout + run.stderr
    assert list(temp.iterdir()) == []
    assert list(real_data.iterdir()) == []


def test_keep_leaves_the_folder_and_says_where(tmp_path):
    suite, temp = _suite(tmp_path)
    run = subprocess.run(_cmd(), cwd=suite, env=_fresh_env(temp, THEMIS_TEST_KEEP="1"), capture_output=True, text=True,
                         timeout=120)
    [kept] = temp.iterdir()
    assert run.returncode == 0 and f"kept this run's files (THEMIS_TEST_KEEP=1): {kept}" in run.stdout
    assert (kept / "data" / "library" / "c.3mf").exists()
    assert run_dir.sweep_abandoned(temp) == [] and kept.exists()       # kept on purpose: a later run doesn't sweep it


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL")
def test_the_next_run_removes_what_a_killed_run_left_and_not_a_running_one(tmp_path):
    suite, temp = _suite(tmp_path, "import time; time.sleep(120)")
    child = subprocess.Popen(_cmd(), cwd=suite, env=_fresh_env(temp), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wrote = lambda: list(temp.glob(f"{run_dir.PREFIX}*/data/library/c.3mf"))  # noqa: E731
        deadline = time.monotonic() + 60
        while not wrote() and time.monotonic() < deadline:
            time.sleep(0.05)
        [folder] = temp.iterdir()
        assert run_dir.sweep_abandoned(temp) == [] and wrote()         # still running: its lock is held
        child.send_signal(signal.SIGKILL)
        child.wait(timeout=30)
        assert folder.exists()                                         # nothing could clean up
        assert run_dir.sweep_abandoned(temp) == [folder] and not folder.exists()
    finally:
        child.kill()
        child.wait()


def test_the_sweep_leaves_folders_that_are_not_a_test_run(tmp_path):
    mine = tmp_path / f"{run_dir.PREFIX}notes"                         # the name matches, but no run made it
    mine.mkdir()
    (mine / "keep.txt").write_text("x")
    (tmp_path / "other").mkdir()
    assert run_dir.sweep_abandoned(tmp_path) == []
    assert (mine / "keep.txt").exists()


def test_this_run_writes_inside_its_own_folder():
    root = Path(os.environ[run_dir.ENV])
    from app.database import DB_PATH
    for path in (Path(tempfile.gettempdir()), Path(tempfile.mkdtemp()), DB_PATH, get_library_dir(), get_filecache_dir(),
                 get_job_history_dir()):
        assert root in path.parents


def test_no_test_uses_a_fixed_temp_path_as_a_data_dir():
    """`Path("/tmp")` as a data dir writes `/tmp/gcode/…` (`C:\\tmp` on Windows), outside the run's folder."""
    fixed = re.compile(r"""data_dir\s*=\s*(Path\()?["']/tmp""")
    assert fixed.search('slicer._data_dir = Path("/tmp")')
    found = [str(p.relative_to(BACKEND)) for p in (BACKEND / "tests").rglob("*.py")
             if p.name != Path(__file__).name and fixed.search(p.read_text(encoding="utf-8"))]
    assert found == []


def test_the_job_history_folder_says_what_it_is(tmp_path, monkeypatch):
    monkeypatch.setenv("THEMIS_DATA_DIR", str(tmp_path))
    folder = get_job_history_dir()
    readme = folder / "README.txt"
    assert folder == tmp_path / "job-history" and "job history" in readme.read_text(encoding="utf-8")
    assert readme.read_text(encoding="utf-8") == JOB_HISTORY_README
    readme.write_text("my note", encoding="utf-8")
    get_job_history_dir()
    assert readme.read_text(encoding="utf-8") == "my note"             # written once, never put back over an edit
