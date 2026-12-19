"""tests/sharding.py: every collected test runs in exactly one CI shard, and the shards are balanced."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.sharding import parse, shard_of_each_file, split


def _items(counts: dict[str, int]):
    return [SimpleNamespace(path=Path(f), name=f"{f}::{n}") for f, c in counts.items() for n in range(c)]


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
        assert {str(item.path) for item in kept} == {f for f, s in assignment.items() if s == i}


def test_shards_are_balanced_by_test_count():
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
