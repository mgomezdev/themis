"""What the other local test tools write is removed too: the printer checks' recordings (protocol_verification/captures.py) and
the browser tests' backend data dir (scripts/run_browser_backend.py). The backend suite's own files: tests/test_run_dir.py."""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from protocol_verification import captures

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def session():
    return SimpleNamespace(testsfailed=0, exitstatus=pytest.ExitCode.OK)


@pytest.fixture(autouse=True)
def _no_capture_env(monkeypatch):
    for name in ("THEMIS_VERIFY_CAPTURE", "THEMIS_VERIFY_CAPTURE_DIR"):
        monkeypatch.delenv(name, raising=False)


def _record(session, folder, during=lambda: None) -> list[str]:
    """One contract run that writes both files; the names left afterwards."""
    with captures.recording("u1", session, default_dir=folder) as (capture, findings):
        capture.write_text("{}\n")
        findings.write_text("{}")
        during()
    return sorted(p.suffix for p in folder.iterdir()) if folder.exists() else []


def test_a_passing_printer_check_leaves_no_recording(tmp_path, session):
    assert _record(session, tmp_path / "captures") == []
    assert not (tmp_path / "captures").exists()


def test_a_passing_printer_check_leaves_earlier_evidence_alone(tmp_path, session):
    folder = tmp_path / "captures"
    folder.mkdir()
    (folder / "u1-20260101-000000.jsonl").write_text("an earlier failure")
    assert _record(session, folder) == [".jsonl"]
    assert (folder / "u1-20260101-000000.jsonl").read_text() == "an earlier failure"


def test_a_failing_or_interrupted_printer_check_keeps_its_recording_and_says_where(tmp_path, session, capsys):
    def fail():
        session.testsfailed += 1
    assert _record(session, tmp_path / "a", fail) == [".json", ".jsonl"]
    assert str(tmp_path / "a") in capsys.readouterr().out

    def interrupt():
        session.exitstatus = pytest.ExitCode.INTERRUPTED
    assert _record(SimpleNamespace(testsfailed=0, exitstatus=0), tmp_path / "b") == []
    session.testsfailed = 0
    assert _record(session, tmp_path / "c", interrupt) == [".json", ".jsonl"]

    def cannot_connect():
        pytest.fail("no printer")
    with pytest.raises(pytest.fail.Exception):
        _record(session, tmp_path / "d", cannot_connect)
    assert len(list((tmp_path / "d").iterdir())) == 2


def test_an_earlier_failure_in_the_session_does_not_keep_a_passing_check_s_recording(tmp_path, session):
    session.testsfailed = 3
    assert _record(session, tmp_path / "captures") == []


def test_a_recording_asked_for_is_kept(tmp_path, session, monkeypatch):
    monkeypatch.setenv("THEMIS_VERIFY_CAPTURE", "1")
    assert _record(session, tmp_path / "a") == [".json", ".jsonl"]
    monkeypatch.delenv("THEMIS_VERIFY_CAPTURE")
    monkeypatch.setenv("THEMIS_VERIFY_CAPTURE_DIR", str(tmp_path / "mine"))
    _record(session, tmp_path / "b")
    assert len(list((tmp_path / "mine").iterdir())) == 2
    monkeypatch.setenv("THEMIS_VERIFY_CAPTURE", "0")
    with captures.recording("u1", session, default_dir=tmp_path / "c") as paths:
        assert paths == (None, None)
    assert not (tmp_path / "c").exists()


@pytest.fixture
def browser_backend(monkeypatch):
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace())
    spec = importlib.util.spec_from_file_location("run_browser_backend", ROOT / "scripts" / "run_browser_backend.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_browser_backend_removes_its_data_dir(tmp_path, monkeypatch, browser_backend):
    monkeypatch.setenv("THEMIS_BROWSER_DATA_DIR", str(tmp_path / "named"))
    with browser_backend.scratch_data() as data:
        assert data == str(tmp_path / "named")
        (Path(data) / "themis.db").write_text("x")
    assert not (tmp_path / "named").exists()
    monkeypatch.delenv("THEMIS_BROWSER_DATA_DIR")
    with browser_backend.scratch_data() as data:
        assert Path(data).is_dir()
    assert not Path(data).exists()


def test_the_browser_backend_never_adopts_a_folder_that_exists(tmp_path, monkeypatch, browser_backend):
    (tmp_path / "themis.db").write_text("someone's data")
    monkeypatch.setenv("THEMIS_BROWSER_DATA_DIR", str(tmp_path))
    with pytest.raises(FileExistsError):
        with browser_backend.scratch_data():
            pass
    assert (tmp_path / "themis.db").read_text() == "someone's data"
