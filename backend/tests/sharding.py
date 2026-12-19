"""Split the suite into N CI shards (`THEMIS_TEST_SHARD=i/N`, 1-based), whole test files at a time.

Files go, largest first, to the shard with the fewest tests so far: deterministic for a given collection (every xdist
worker computes the same split), balanced by test count, and every collected test lands in exactly one shard.
"""
from collections import Counter


def parse(spec: str) -> tuple[int, int]:
    index, total = (int(part) for part in spec.split("/"))
    if not 1 <= index <= total:
        raise ValueError(f"THEMIS_TEST_SHARD={spec!r}: expected i/N with 1 <= i <= N")
    return index, total


def shard_of_each_file(counts: dict[str, int], total: int) -> dict[str, int]:
    load = [0] * total
    assignment = {}
    for path in sorted(counts, key=lambda p: (-counts[p], p)):
        shard = min(range(total), key=lambda s: (load[s], s))
        assignment[path] = shard + 1
        load[shard] += counts[path]
    return assignment


def split(items: list, spec: str) -> tuple[list, list]:
    """(kept, deselected) for shard `spec`, keyed on each item's file path."""
    index, total = parse(spec)
    files = [str(item.path) for item in items]
    assignment = shard_of_each_file(Counter(files), total)
    kept = [item for item, path in zip(items, files) if assignment[path] == index]
    dropped = [item for item, path in zip(items, files) if assignment[path] != index]
    return kept, dropped
