"""Library + filecache artifact stores and the collision-naming policy on top of them (BIZ-285).

Both stores are rebuilt per call from `config` (cheap; tests and `THEMIS_*_DIR` overrides take effect immediately).
The library store keeps emptied folders (they are user-visible objects: `POST/DELETE /files/folders`). Blocking API:
call from a worker thread. Design: docs/architecture/artifact-storage.md.
"""
from __future__ import annotations

import contextlib
import dataclasses
from pathlib import Path
from typing import BinaryIO, Callable, Collection, Iterator, TypeVar

from .. import config
from .artifact_store import (
    ArtifactExists, ArtifactInfo, ArtifactNotFound, ArtifactStore, ArtifactWriter, InvalidArtifactKey, LocalDiskArtifactStore,
    PART_SUFFIX,
)
from .library_scanner import name_candidates


# ── job history routing (BIZ-441) ─────────────────────────────────────────────────────────────────────────────────
# Files Themis creates for a job (saved slices, pack 3MFs) keep an `uploaded_files` row like a library file, so every
# FK and every reader of `relative_path` keeps working, but their key carries this reserved prefix and the store below
# routes it to the Themis-owned job history store (`<data>/job-history/`), never the library folder. The library views
# (list, tree, rescan, rename, move) skip such rows: `is_history_key` / `UploadedFile.in_history`.
HISTORY_PREFIX = "job-history:/"


def is_history_key(key: str | None) -> bool:
    return bool(key) and key.startswith(HISTORY_PREFIX)   # type: ignore[union-attr]


def history_key(key: str) -> str:
    """The `uploaded_files.relative_path` of history-store key `key`."""
    return f"{HISTORY_PREFIX}{key}"


def get_history_store() -> LocalDiskArtifactStore:
    """The job history store itself, keyed without the prefix (closeout snapshots, plugin outputs). Write once: callers
    never pass `overwrite=True` (the routed library store refuses it outright)."""
    return LocalDiskArtifactStore(config.get_job_history_dir(), prune_empty=True)


class LibraryStore(LocalDiskArtifactStore):
    """The library store, plus `job-history:/<key>` keys routed to the job history store. History keys are write-once
    (`overwrite=True` and moves between the two areas are refused) and never listed by `list("")`."""

    def __init__(self, root: Path | str, history: LocalDiskArtifactStore, *, prune_empty: bool = False) -> None:
        super().__init__(root, prune_empty=prune_empty)
        self.history = history

    @staticmethod
    def _strip(key: str) -> str:
        return key[len(HISTORY_PREFIX):]

    @staticmethod
    def _wrap(info: ArtifactInfo) -> ArtifactInfo:
        return dataclasses.replace(info, key=history_key(info.key))

    def local_path(self, key: str) -> Path:
        return self.history.local_path(self._strip(key)) if is_history_key(key) else super().local_path(key)

    @contextlib.contextmanager
    def writer(self, key: str, *, overwrite: bool = False, expected_sha256: str | None = None) -> Iterator[ArtifactWriter]:
        if not is_history_key(key):
            with super().writer(key, overwrite=overwrite, expected_sha256=expected_sha256) as w:
                yield w
            return
        # `overwrite` is never passed on: a history key is written once, so a second write raises `ArtifactExists`.
        with self.history.writer(self._strip(key), expected_sha256=expected_sha256) as w:
            yield w
        assert w.info is not None
        w.info = self._wrap(w.info)

    def open(self, key: str) -> BinaryIO:
        return self.history.open(self._strip(key)) if is_history_key(key) else super().open(key)

    def stat(self, key: str) -> ArtifactInfo:
        return self._wrap(self.history.stat(self._strip(key))) if is_history_key(key) else super().stat(key)

    def list(self, prefix: str = "") -> Iterator[ArtifactInfo]:
        if is_history_key(prefix):
            return iter([self._wrap(i) for i in self.history.list(self._strip(prefix))])
        hist = self.history.root.resolve()
        # A library configured around the data dir must still never list the history folder as library files, and a
        # library folder literally named `job-history:` is unaddressable (its keys would route to the history store).
        # no zero-argument super() inside the comprehension: before Python 3.12 it is its own scope and super() fails
        base_list, base_path = super().list, super().local_path
        return iter([i for i in base_list(prefix)
                     if not is_history_key(i.key)
                     and hist != (p := base_path(i.key).resolve()) and hist not in p.parents])

    @contextlib.contextmanager
    def materialize(self, key: str) -> Iterator[Path]:
        if is_history_key(key):
            with self.history.materialize(self._strip(key)) as p:
                yield p
        else:
            with super().materialize(key) as p:
                yield p

    def delete(self, key: str, *, missing_ok: bool = False) -> None:
        if is_history_key(key):
            self.history.delete(self._strip(key), missing_ok=missing_ok)
        else:
            super().delete(key, missing_ok=missing_ok)

    def delete_prefix(self, prefix: str) -> int:
        return self.history.delete_prefix(self._strip(prefix)) if is_history_key(prefix) else super().delete_prefix(prefix)

    def move(self, src: str, dst: str, *, overwrite: bool = False) -> ArtifactInfo:
        if is_history_key(src) != is_history_key(dst):
            raise InvalidArtifactKey(f"cannot move between the library and the job history: {src!r} -> {dst!r}")
        if not is_history_key(src):
            return super().move(src, dst, overwrite=overwrite)
        return self._wrap(self.history.move(self._strip(src), self._strip(dst)))


def get_library_store(*, prune_empty: bool = False) -> LibraryStore:
    """`prune_empty=True` only for flows that stage under a throwaway folder and move out of it: the scratch folder then
    vanishes with its last artifact instead of lingering as a user-visible folder. `job-history:/` keys go to the job
    history store (see `LibraryStore`)."""
    return LibraryStore(config.get_library_dir(), get_history_store(), prune_empty=prune_empty)


def get_filecache_store() -> LocalDiskArtifactStore:
    return LocalDiskArtifactStore(config.get_filecache_dir())


def is_reserved_name(name: str) -> bool:
    """Names the store hides from `list` (in-flight temps). A real artifact called `x.part` would be invisible."""
    return name.endswith(PART_SUFFIX)


def join_key(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def folder_key(key: str) -> str:
    """Parent folder of a key ('' for the root)."""
    return key.rpartition("/")[0]


def key_name(key: str) -> str:
    return key.rpartition("/")[2]


def unique_key(store: ArtifactStore, folder: str, filename: str, taken: Collection[str] = ()) -> str:
    """First free `folder/<filename>` / `<stem> (n)<ext>` key (advisory: use `move_unique` to claim one race-free). `taken`: keys
    that aren't free although nothing is stored there."""
    for name in name_candidates(filename):
        key = join_key(folder, name)
        if key not in taken and not store.exists(key):
            return key
    raise AssertionError("unreachable")


def move_unique(store: ArtifactStore, src_key: str, folder: str, filename: str, taken: Collection[str] = ()) -> ArtifactInfo:
    """Move `src_key` to a free name in `folder`. The store's move is exclusive, so a name taken in the meantime
    (`ArtifactExists`, including by a directory) just advances to the next candidate. `taken`: as in `unique_key`."""
    for name in name_candidates(filename):
        key = join_key(folder, name)
        if key in taken or store.exists(key):
            continue
        try:
            return store.move(src_key, key)
        except ArtifactExists:
            continue
    raise AssertionError("unreachable")


def put_file_unique(store: ArtifactStore, src: Path | str, folder: str, filename: str) -> ArtifactInfo:
    """Publish the local file `src` as a new artifact in `folder` under the first free name (`name`, `name (2)`, ...). The
    store's create is exclusive, so two concurrent publishers can never pick (and clobber) the same name: the loser sees
    `ArtifactExists` and takes the next candidate. Blocking: call from a worker thread."""
    for name in name_candidates(filename):
        key = join_key(folder, name)
        if store.exists(key):   # skip the copy for a taken name; the exclusive create below still decides races
            continue
        try:
            return store.put_file(key, src)
        except ArtifactExists:
            continue
    raise AssertionError("unreachable")


T = TypeVar("T")


def with_local_path(store: ArtifactStore, key: str, fn: Callable[[str], T], default: T) -> T:
    """Run a path-bound reader (`zipfile`, the format provider) on `key` via `materialize`; `default` when the artifact is
    absent or its key is unusable (what those readers already return for a missing file). Blocking: call from a worker thread."""
    try:
        with store.materialize(key) as path:
            return fn(str(path))
    except (ArtifactNotFound, InvalidArtifactKey):
        return default
