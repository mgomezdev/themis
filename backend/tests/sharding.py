"""Split the suite into N CI shards (`THEMIS_TEST_SHARD=i/N`, 1-based), whole test files at a time, balanced by time.

Each file weighs its recorded run time (`tests/test_durations.json`, seconds per file, relative to `backend/`). A file
with no record (new, or renamed) weighs its test count times the median recorded seconds per test, so it still lands
somewhere sensible. Files go, heaviest first, to the shard with the least weight so far: deterministic for a given
collection and durations file (every xdist worker computes the same split), and every collected test lands in exactly
one shard, whatever the durations say. Stale durations only cost balance, never coverage.

Refresh the durations from CI, whose runners (with coverage on) are several times slower than a dev machine and not
uniformly so: download the `backend-durations-*` artifacts of a recent green run, then from `backend/`:
    python -m tests.sharding merge tests/test_durations.json durations-shard1.json durations-shard2.json ...
(`THEMIS_RECORD_DURATIONS=<file> pytest -n auto` records them locally the same way.)
"""
import json
import statistics
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
DURATIONS = Path(__file__).with_name("test_durations.json")


def parse(spec: str) -> tuple[int, int]:
    index, total = (int(part) for part in spec.split("/"))
    if not 1 <= index <= total:
        raise ValueError(f"THEMIS_TEST_SHARD={spec!r}: expected i/N with 1 <= i <= N")
    return index, total


def load_durations(path: Path = DURATIONS) -> dict[str, dict]:
    """{file: {"seconds": float, "tests": int}}; empty when the file is missing."""
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def weights(counts: dict[str, int], durations: dict[str, dict]) -> dict[str, float]:
    per_test = [d["seconds"] / d["tests"] for d in durations.values() if d.get("tests")]
    default = statistics.median(per_test) if per_test else 1.0
    return {path: float(durations[path]["seconds"]) if path in durations else counts[path] * default
            for path in counts}


def shard_of_each_file(weight: dict[str, float], total: int) -> dict[str, int]:
    load = [0.0] * total
    assignment = {}
    for path in sorted(weight, key=lambda p: (-weight[p], p)):
        shard = min(range(total), key=lambda s: (load[s], s))
        assignment[path] = shard + 1
        load[shard] += weight[path]
    return assignment


def relative(path) -> str:
    path = Path(path).resolve()
    try:
        return path.relative_to(BACKEND).as_posix()
    except ValueError:
        return path.as_posix()


def split(items: list, spec: str, durations: dict[str, dict] | None = None) -> tuple[list, list]:
    """(kept, deselected) for shard `spec`, keyed on each item's file path."""
    index, total = parse(spec)
    files = [relative(item.path) for item in items]
    counts = Counter(files)
    assignment = shard_of_each_file(weights(counts, load_durations() if durations is None else durations), total)
    kept = [item for item, path in zip(items, files) if assignment[path] == index]
    dropped = [item for item, path in zip(items, files) if assignment[path] != index]
    return kept, dropped


class DurationRecorder:
    """pytest plugin: sums setup+call+teardown time per test file and writes the durations file at session end.

    Under xdist it runs on the controller, which receives every worker's reports."""

    def __init__(self, out: Path):
        self.out = out
        self.seconds: Counter = Counter()
        self.tests: dict[str, set] = {}

    def pytest_runtest_logreport(self, report):
        path = relative(BACKEND / report.nodeid.split("::")[0])
        self.seconds[path] += report.duration
        self.tests.setdefault(path, set()).add(report.nodeid)

    def pytest_sessionfinish(self, session):
        if getattr(session.config, "workerinput", None) is not None or not self.seconds:
            return
        data = {p: {"seconds": round(self.seconds[p], 2), "tests": len(self.tests[p])} for p in sorted(self.seconds)}
        self.out.write_text(json.dumps(data, indent=1) + "\n")


def merge(out: Path, sources: list[Path]) -> None:
    """Union of per-shard duration files (their files are disjoint) into one durations file."""
    data: dict[str, dict] = {}
    for source in sources:
        data.update(load_durations(source))
    out.write_text(json.dumps(dict(sorted(data.items())), indent=1) + "\n")


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 4 or sys.argv[1] != "merge":
        sys.exit("usage: python -m tests.sharding merge OUT.json IN.json [IN.json ...]")
    merge(Path(sys.argv[2]), [Path(a) for a in sys.argv[3:]])
