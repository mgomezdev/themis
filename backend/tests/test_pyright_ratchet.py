"""The pyright ratchet script: a rise fails, a drop passes, ``--update`` never raises a count."""

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "pyright_ratchet.py"
_spec = importlib.util.spec_from_file_location("pyright_ratchet", _SCRIPT)
ratchet = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ratchet)


def _report(root: Path, errors: dict[str, int], severity: str = "error") -> dict:
    diags = [
        {"file": str(root / rel), "severity": severity, "message": "x", "rule": "reportX"}
        for rel, n in errors.items()
        for _ in range(n)
    ]
    return {"generalDiagnostics": diags, "summary": {"filesAnalyzed": 10}}


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run main() against a fake pyright report and a baseline file; returns (exit code, baseline dict)."""

    def _run(baseline: dict, current: dict, *argv: str, severity: str = "error"):
        base = tmp_path / "baseline.json"
        base.write_text(json.dumps(baseline))
        monkeypatch.setattr(ratchet, "BACKEND_DIR", tmp_path)
        monkeypatch.setattr(ratchet, "run_pyright", lambda _p: _report(tmp_path, current, severity))
        code = ratchet.main(["--baseline", str(base), *argv])
        return code, json.loads(base.read_text())

    return _run


def test_count_errors_is_per_file_relative_and_errors_only(tmp_path):
    report = _report(tmp_path, {"app/a.py": 2, "app/b.py": 1})
    report["generalDiagnostics"].append({"file": str(tmp_path / "app/a.py"), "severity": "warning"})
    assert ratchet.count_errors(report, tmp_path) == {"app/a.py": 2, "app/b.py": 1}


def test_rise_fails(run, capsys):
    code, _ = run({"app/a.py": 2}, {"app/a.py": 3})
    assert code == 1
    assert "app/a.py: 2 -> 3" in capsys.readouterr().out


def test_unbaselined_file_with_errors_fails(run, capsys):
    code, _ = run({"app/a.py": 2}, {"app/a.py": 2, "app/new.py": 1})
    assert code == 1
    assert "app/new.py" in capsys.readouterr().out


def test_unchanged_passes(run):
    assert run({"app/a.py": 2}, {"app/a.py": 2})[0] == 0


def test_drop_passes_and_is_reported_but_not_written_without_update(run, capsys):
    code, baseline = run({"app/a.py": 3}, {"app/a.py": 1})
    assert code == 0
    assert "app/a.py: 3 -> 1" in capsys.readouterr().out
    assert baseline == {"app/a.py": 3}


def test_update_lowers_counts_and_drops_cleared_files(run):
    code, baseline = run({"app/a.py": 3, "app/b.py": 2}, {"app/a.py": 1}, "--update")
    assert code == 0
    assert baseline == {"app/a.py": 1}


def test_update_never_raises_a_count_or_adds_a_file(run):
    code, baseline = run({"app/a.py": 2}, {"app/a.py": 3, "app/new.py": 1}, "--update")
    assert code == 1
    assert baseline == {"app/a.py": 2}


def test_lowered_baseline_never_raises():
    assert ratchet.lowered_baseline({"a": 5, "n": 1}, {"a": 2, "b": 1}) == {"a": 2}


def test_run_that_analysed_no_files_fails(tmp_path, monkeypatch, capsys):
    base = tmp_path / "baseline.json"
    base.write_text(json.dumps({"app/a.py": 3}))
    monkeypatch.setattr(ratchet, "run_pyright", lambda _p: {"generalDiagnostics": [], "summary": {"filesAnalyzed": 0}})
    assert ratchet.main(["--baseline", str(base)]) == 1
    assert "analysed no files" in capsys.readouterr().out
