"""Diff two response recordings (see tests/response_recorder.py) and fail on any difference.

    python scripts/response_parity.py <before-dir> <after-dir> [--routes <glob>]... [--also-before <dir>]...

Record with `THEMIS_RECORD_RESPONSES=<dir> pytest -n auto` on the unchanged code, change the code, record again into another dir, run this.
`--routes` globs match `"<METHOD> <path template>"` (e.g. `"* /api/v1/printers*"`); default is every route. A response present on only one
side, or with a different status or body, is a difference. A few responses depend on timing (a printer that connects a moment after
it is created): record the baseline a second time and pass it as `--also-before`; an after-response that equals ANY baseline
recording of that call is not a difference. Exit 0 = identical for the routes in scope."""
from __future__ import annotations

import argparse
import fnmatch
import json
import sys
from collections import Counter
from pathlib import Path


def load(directory: Path) -> dict[tuple, dict]:
    """Rows keyed (test, method, url, n-th occurrence of that call in the test)."""
    seen: Counter = Counter()
    rows: dict[tuple, dict] = {}
    for file in sorted(directory.glob("*.jsonl")):
        for line in file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            base = (row["test"], row["method"], row["url"])
            seen[base] += 1
            rows[(*base, seen[base])] = row
    return rows


def _canon(body) -> str:
    """Canonical JSON text: unlike `==`, it tells `1` from `1.0` (and `0` from `false`)."""
    return json.dumps(body, sort_keys=True, ensure_ascii=False)


def in_scope(row: dict, patterns: list[str]) -> bool:
    label = f"{row['method']} {row['route']}"
    return not patterns or any(fnmatch.fnmatch(label, p) for p in patterns)


def compare(before: dict[tuple, dict], after: dict[tuple, dict], patterns: list[str],
            also_before: list[dict[tuple, dict]] | None = None) -> tuple[int, int, list[str]]:
    """(compared, skipped out of scope, difference descriptions)."""
    diffs: list[str] = []
    compared = skipped = 0
    for key in sorted(before.keys() | after.keys()):
        b, a = before.get(key), after.get(key)
        row = b or a
        assert row is not None
        if not in_scope(row, patterns):
            skipped += 1
            continue
        compared += 1
        label = f"{key[0]} :: {key[1]} {key[2]} (#{key[3]})"
        if b is None or a is None:
            diffs.append(f"{label}: only in {'after' if b is None else 'before'}")
        elif (b["status"], _canon(b["body"])) != (a["status"], _canon(a["body"])) and not any(
                (o := alt.get(key)) is not None and (o["status"], _canon(o["body"])) == (a["status"], _canon(a["body"]))
                for alt in also_before or []):
            diffs.append(f"{label}: status {b['status']} -> {a['status']}\n    before: {json.dumps(b['body'], sort_keys=True)[:400]}"
                         f"\n    after:  {json.dumps(a['body'], sort_keys=True)[:400]}")
    return compared, skipped, diffs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("before", type=Path)
    ap.add_argument("after", type=Path)
    ap.add_argument("--routes", action="append", default=[], help='glob over "<METHOD> <path template>"; repeatable')
    ap.add_argument("--also-before", type=Path, action="append", default=[], help="a second baseline recording (absorbs timing flakes)")
    args = ap.parse_args(argv)
    compared, skipped, diffs = compare(load(args.before), load(args.after), args.routes, [load(d) for d in args.also_before])
    for d in diffs:
        print("DIFF", d)
    print(f"parity: {compared} responses compared, {len(diffs)} differences, {skipped} out of scope")
    return 1 if diffs or compared == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
