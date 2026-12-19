"""tests/sharding.py: every collected test runs in exactly one CI shard, and the shards are balanced by recorded time."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tests.sharding import BACKEND, DURATIONS, DurationRecorder, load_durations, merge, parse, shard_of_each_file, \
    split, weights


def _items(counts: dict[str, int]):
    return [SimpleNamespace(path=BACKEND / f, name=f"{f}::{n}") for f, c in counts.items() for n in range(c)]


COUNTS = {"tests/a.py": 40, "tests/b.py": 30, "tests/c.py": 25, "tests/d.py": 20, "tests/e.py": 5, "tests/f.py": 1}


@pytest.mark.parametrize("total", [1, 2, 3, 4])
def test_every_test_runs_in_exactly_one_shard(total):
    items = _items(COUNTS)
    seen = [item.name for i in range(1, total + 1) for item in split(items, f"{i}/{total}")[0]]
    assert sorted(seen) == sorted(item.name for item in items)


def test_kept_and_deselected_partition_the_collection():
    items = _items(COUNTS)
    kept, dropped = split(items, "2/3")
    assert kept and dropped and len(kept) + len(dropped) == len(items)
    assert not {i.name for i in kept} & {i.name for i in dropped}


def test_a_file_is_never_split_across_shards():
    assignment = shard_of_each_file(COUNTS, 3)
    for i in (1, 2, 3):
        kept, _ = split(_items(COUNTS), f"{i}/3")
        assert {item.path.relative_to(BACKEND).as_posix() for item in kept} == {f for f, s in assignment.items() if s == i}


def test_greedy_split_balances_the_weights_it_is_given():
    assignment = shard_of_each_file(COUNTS, 3)
    loads = [sum(c for f, c in COUNTS.items() if assignment[f] == s) for s in (1, 2, 3)]
    assert sorted(loads) == [36, 40, 45]          # greedy, largest file first: a 3-way split of 121 tests


def test_the_split_ignores_collection_order():
    forward = shard_of_each_file(COUNTS, 3)
    backward = shard_of_each_file(dict(reversed(list(COUNTS.items()))), 3)
    assert forward == backward


@pytest.mark.parametrize("spec", ["0/3", "4/3", "1/0", "x/3"])
def test_a_malformed_spec_is_refused(spec):
    with pytest.raises(ValueError):
        parse(spec)


def test_recorded_time_outweighs_test_count():
    # a.py has the most tests but is quick; f.py has one slow test. Count-balancing would pair f.py with a light load
    # and leave the 60s file sharing a shard; time-balancing gives the slow file a shard to itself.
    durations = {f: {"seconds": float(c) * 0.1, "tests": c} for f, c in COUNTS.items()}
    durations["tests/f.py"] = {"seconds": 60.0, "tests": 1}
    assignment = shard_of_each_file(weights(COUNTS, durations), 3)
    alone = [s for s in (1, 2, 3) if [f for f, x in assignment.items() if x == s] == ["tests/f.py"]]
    assert alone, assignment
    by_count = shard_of_each_file({f: float(c) for f, c in COUNTS.items()}, 3)
    assert [f for f, x in by_count.items() if x == by_count["tests/f.py"]] != ["tests/f.py"]


def test_a_file_without_a_record_weighs_its_tests_at_the_median_rate():
    durations = {"tests/a.py": {"seconds": 4.0, "tests": 40}, "tests/b.py": {"seconds": 6.0, "tests": 30},
                 "tests/c.py": {"seconds": 50.0, "tests": 25}}          # 0.1, 0.2, 2.0 s/test: median 0.2
    w = weights({"tests/a.py": 40, "tests/new.py": 10}, durations)
    assert w == {"tests/a.py": 4.0, "tests/new.py": pytest.approx(2.0)}
    assert weights({"tests/x.py": 3}, {}) == {"tests/x.py": 3.0}        # no records at all: one unit per test


def test_split_reads_durations_and_still_partitions_every_test():
    items = _items(COUNTS)
    durations = {f: {"seconds": float(c) * 0.1, "tests": c} for f, c in COUNTS.items() if f != "tests/e.py"}
    durations["tests/f.py"] = {"seconds": 99.0, "tests": 1}
    durations["tests/gone.py"] = {"seconds": 5.0, "tests": 3}             # recorded, no longer collected
    shards = [split(items, f"{i}/3", durations)[0] for i in (1, 2, 3)]
    assert sorted(i.name for shard in shards for i in shard) == sorted(i.name for i in items)
    assert [i.name for i in next(s for s in shards if any(i.path.name == "f.py" for i in s))] == ["tests/f.py::0"]


def test_the_committed_durations_cover_the_suite():
    data = load_durations()
    assert data, f"{DURATIONS} missing or empty"
    assert all(d["seconds"] >= 0 and d["tests"] > 0 for d in data.values())
    on_disk = {p.relative_to(BACKEND).as_posix() for p in (BACKEND / "tests").rglob("test_*.py")}
    assert len(set(data) & on_disk) >= 0.9 * len(on_disk)     # stale entries are harmless; mostly-missing is not


def test_the_recorder_sums_phases_per_file_and_writes_on_the_controller_only(tmp_path):
    out = tmp_path / "d.json"
    rec = DurationRecorder(out)
    for nodeid, duration in [("tests/x.py::a", 1.0), ("tests/x.py::a", 0.5), ("tests/x.py::b", 2.0),
                             ("tests/y.py::C::d", 0.25)]:
        rec.pytest_runtest_logreport(SimpleNamespace(nodeid=nodeid, duration=duration))
    rec.pytest_sessionfinish(SimpleNamespace(config=SimpleNamespace(workerinput={"workerid": "gw0"})))
    assert not out.exists()
    rec.pytest_sessionfinish(SimpleNamespace(config=SimpleNamespace()))
    assert json.loads(out.read_text()) == {"tests/x.py": {"seconds": 3.5, "tests": 2},
                                           "tests/y.py": {"seconds": 0.25, "tests": 1}}


def test_recording_is_wired_through_conftest_under_xdist(tmp_path):
    out = tmp_path / "d.json"
    env = {**os.environ, "THEMIS_RECORD_DURATIONS": str(out)}
    env.pop("THEMIS_TEST_SHARD", None)
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-n", "2", "-p", "no:cacheprovider", "--no-cov",
                          "tests/test_ci_gate.py"], cwd=BACKEND, env=env, capture_output=True, text=True,
                         timeout=180)
    assert run.returncode == 0, run.stdout + run.stderr
    data = json.loads(out.read_text())
    assert list(data) == ["tests/test_ci_gate.py"] and data["tests/test_ci_gate.py"]["tests"] > 10


def test_merge_unions_the_shard_files(tmp_path):
    (tmp_path / "1.json").write_text(json.dumps({"tests/b.py": {"seconds": 2.0, "tests": 1}}))
    (tmp_path / "2.json").write_text(json.dumps({"tests/a.py": {"seconds": 1.0, "tests": 3}}))
    merge(tmp_path / "out.json", [tmp_path / "1.json", tmp_path / "2.json"])
    assert list(json.loads((tmp_path / "out.json").read_text())) == ["tests/a.py", "tests/b.py"]


def test_split_defaults_to_the_committed_durations(monkeypatch):
    seen = []
    recorded = {f: {"seconds": float(c), "tests": c} for f, c in COUNTS.items()} | {"tests/f.py": {"seconds": 1e6, "tests": 1}}
    monkeypatch.setattr("tests.sharding.load_durations", lambda: seen.append(1) or recorded)
    shards = [split(_items(COUNTS), f"{i}/3")[0] for i in (1, 2, 3)]
    assert seen and any([i.name for i in s] == ["tests/f.py::0"] for s in shards)
