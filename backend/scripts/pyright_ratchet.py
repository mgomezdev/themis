"""Ratchet pyright error counts per file against a committed baseline.

Runs ``pyright --outputjson`` and compares per-file error counts with ``pyright-baseline.json``
(``{path: count}``, paths relative to ``backend/``, posix separators). Fails when a file's count rises or
a file not in the baseline has errors. Prints files that improved. ``--update`` rewrites the baseline with
lower counts only (never raises one, never adds a file). A per-file count, not a pyright-native baseline,
so pyright upgrades don't churn it.

Usage (from ``backend/``)::

    python scripts/pyright_ratchet.py [--pythonpath PATH] [--update]

CI has no ``.venv``, so it passes ``--pythonpath "$(which python)"``.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
DEFAULT_BASELINE = BACKEND_DIR / "pyright-baseline.json"


def count_errors(report: dict, root: Path) -> dict[str, int]:
    """Per-file count of error-severity diagnostics, keyed by path relative to ``root``."""
    counts: dict[str, int] = {}
    for diag in report.get("generalDiagnostics", []):
        if diag.get("severity") != "error":
            continue
        path = Path(diag["file"])
        try:
            key = path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            key = path.as_posix()
        counts[key] = counts.get(key, 0) + 1
    return counts


def compare(
    counts: dict[str, int], baseline: dict[str, int]
) -> tuple[list[str], list[str]]:
    """Return (regressions, improvements) as printable lines."""
    regressions: list[str] = []
    improvements: list[str] = []
    for path in sorted(set(counts) | set(baseline)):
        now = counts.get(path, 0)
        was = baseline.get(path)
        if was is None:
            if now:
                regressions.append(f"{path}: {now} errors (file not in baseline)")
        elif now > was:
            regressions.append(f"{path}: {was} -> {now} errors")
        elif now < was:
            improvements.append(f"{path}: {was} -> {now} errors")
    return regressions, improvements


def lowered_baseline(counts: dict[str, int], baseline: dict[str, int]) -> dict[str, int]:
    """Baseline with counts lowered to the current ones; zero-error files dropped; nothing raised or added."""
    out: dict[str, int] = {}
    for path, was in baseline.items():
        now = min(was, counts.get(path, 0))
        if now:
            out[path] = now
    return dict(sorted(out.items()))


def run_pyright(pythonpath: str | None) -> dict:
    exe = shutil.which("pyright")
    cmd = [exe] if exe else [sys.executable, "-m", "pyright"]
    cmd.append("--outputjson")
    if pythonpath:
        cmd += ["--pythonpath", pythonpath]
    # pyright exits 1 when it finds errors; only the JSON matters here.
    proc = subprocess.run(cmd, cwd=BACKEND_DIR, capture_output=True, text=True)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        sys.stderr.write(proc.stdout + proc.stderr)
        raise SystemExit("pyright did not produce JSON output")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pythonpath", help="interpreter pyright resolves imports from (CI: $(which python))")
    parser.add_argument("--update", action="store_true", help="rewrite the baseline with lower counts only")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    args = parser.parse_args(argv)

    report = run_pyright(args.pythonpath)
    # A misconfigured run (wrong include/cwd) analyses nothing and would pass with zero errors.
    if not report.get("summary", {}).get("filesAnalyzed"):
        print("pyright analysed no files: check [tool.pyright] include and the working directory")
        return 1
    counts = count_errors(report, BACKEND_DIR)
    baseline: dict[str, int] = json.loads(args.baseline.read_text())
    regressions, improvements = compare(counts, baseline)

    total = sum(counts.values())
    print(f"pyright: {total} errors in {len(counts)} files (baseline {sum(baseline.values())})")
    if improvements:
        print("Improved:")
        for line in improvements:
            print(f"  {line}")
    if regressions:
        print("Regressions:")
        for line in regressions:
            print(f"  {line}")
        return 1
    if args.update:
        args.baseline.write_text(json.dumps(lowered_baseline(counts, baseline), indent=2) + "\n")
        print(f"Baseline updated: {args.baseline}")
    elif improvements:
        print("Run with --update to lock in the improvements.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
