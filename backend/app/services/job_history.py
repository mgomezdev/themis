"""Job history store (BIZ-441): what Themis, or a plugin, creates for a job lives under `<data>/job-history/`, never the model
library. Written once, hashed at save, checked on read.

Layout (keys of `library_store.get_history_store()`):
  slices/<source_file_id>/<name>.gcode[.3mf]   saved slices the slice cache reuses (`uploaded_files` row, `job-history:/` key)
  packs/<job ids>/<name>.3mf, packs/pool-<id>/  pack 3MFs (`uploaded_files` row, `job-history:/` key)
  jobs/<job_id>/closeout/<n>.svg                closeout failure snapshots, one per closeout (keyed on the job's record)
  jobs/<job_id>/plugins/<plugin_id>/<name>      plugin outputs (`JobHistoryWriter`)

`migrate_legacy` moves what earlier versions left in the library (`Job Pack 3MFs`, saved slices) and `<data>/closeout`.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import logging
import re
from dataclasses import dataclass
from typing import BinaryIO

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .. import config
from ..models import Job, SlicedVersion, UploadedFile
from .artifact_store import (
    ArtifactError, ArtifactExists, ArtifactInfo, ArtifactIntegrityError, ArtifactNotFound, ArtifactStore, LocalDiskArtifactStore,
)
from .library_scanner import folder_of, name_candidates
from .library_store import (
    HISTORY_PREFIX, get_history_store, get_library_store, history_key, is_history_key, join_key, key_name,
)

logger = logging.getLogger(__name__)

LEGACY_PACK_FOLDER = "Job Pack 3MFs"   # where packs lived in the library before BIZ-441
SLICES = "slices"


@dataclass(frozen=True)
class Stored:
    key: str        # the history-store key (no prefix)
    sha256: str
    size: int


# ── writes ─────────────────────────────────────────────────────────────────────────────────────────────────────────

def put_unique(store: ArtifactStore, folder: str, filename: str, data: BinaryIO | bytes) -> ArtifactInfo:
    """Write `data` once under the first free `folder/<name>` (exclusive create: never replaces anything). Blocking."""
    raw = data if isinstance(data, bytes) else None
    for name in name_candidates(filename):
        key = join_key(folder, name)
        if store.exists(key):
            continue
        try:
            return store.put(key, io.BytesIO(raw) if raw is not None else data)   # type: ignore[arg-type]
        except ArtifactExists:
            if raw is None:
                raise   # a stream can't be replayed: the caller retries with a fresh one
    raise AssertionError("unreachable")


_SAFE = re.compile(r"[^A-Za-z0-9._ ()-]+")


def _safe_name(name: str) -> str:
    cleaned = _SAFE.sub("_", key_name(name or "")).strip(" .")
    return cleaned[:180] or "output"


class JobHistoryWriter:
    """What a plugin gets on `PluginContext.job_history`: the only place it writes a per-job output (a timelapse, a photo).
    Files go to `jobs/<job_id>/plugins/<plugin_id>/` in the job history store, written once; the result is the stored key
    and its sha256, for the plugin to put on the job (`job_details_writer`)."""

    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id

    def put_blocking(self, job_id: int, filename: str, data: bytes) -> Stored:
        if not isinstance(job_id, int) or job_id <= 0:
            raise ValueError(f"invalid job id: {job_id!r}")
        info = put_unique(get_history_store(), f"jobs/{job_id}/plugins/{_safe_name(self.plugin_id)}", _safe_name(filename), data)
        assert info.sha256 is not None
        return Stored(info.key, info.sha256, info.size)

    async def put(self, job_id: int, filename: str, data: bytes) -> Stored:
        return await asyncio.to_thread(self.put_blocking, job_id, filename, data)

    def read_blocking(self, key: str, sha256: str) -> bytes:
        """The bytes of an output this plugin stored, checked against the hash `put` returned (`ArtifactIntegrityError`)."""
        if not key.startswith("jobs/") or f"/plugins/{_safe_name(self.plugin_id)}/" not in key:
            raise ArtifactNotFound(key)
        with get_history_store().open(key) as fh:
            data = fh.read()
        if _sha(data) != sha256:
            raise ArtifactIntegrityError(f"job history file {key!r} changed since it was saved")
        return data


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ── integrity ─────────────────────────────────────────────────────────────────────────────────────────────────────

def matches(store: ArtifactStore, key: str, expected: str) -> bool:
    """The stored bytes still hash to `expected`. Blocking. A missing file is not a match."""
    try:
        return bool(expected) and store.sha256(key) == expected
    except ArtifactError:
        return False


async def check(session: AsyncSession, f: UploadedFile, store: ArtifactStore | None = None) -> bool:
    """For a job history row: re-hash its file and flag it `damaged` (logged) when it no longer matches (a history row
    with no recorded hash cannot be checked, so it fails too). Library rows pass. The caller commits."""
    if not is_history_key(f.relative_path):
        return True
    if f.damaged:
        return False
    ok = await asyncio.to_thread(matches, store or get_library_store(), f.relative_path, f.content_hash)
    if not ok:
        f.damaged = True
        logger.warning("job history file %s (%s) does not match its saved hash: flagged damaged, not reused",
                       f.id, f.relative_path)
    return ok


# ── legacy migration ──────────────────────────────────────────────────────────────────────────────────────────────

def _copy_in(library: ArtifactStore, history: LocalDiskArtifactStore, src_key: str, folder: str, expected: str | None,
             ) -> ArtifactInfo:
    """Copy a library file into the history store (a different filesystem, maybe: copy, not rename), verified against
    `expected` when given. Re-running after a crash finds the earlier copy (same name, same hash) and reuses it."""
    name = key_name(src_key)
    for candidate in name_candidates(name):
        key = join_key(folder, candidate)
        if history.exists(key):
            if expected and history.sha256(key) == expected:
                return dataclasses.replace(history.stat(key), sha256=expected)
            continue
        with library.open(src_key) as fh:
            try:
                return history.put(key, fh, expected_sha256=expected or None)
            except ArtifactExists:
                continue
    raise AssertionError("unreachable")


async def _move_row(session: AsyncSession, library: ArtifactStore, history: LocalDiskArtifactStore, row: UploadedFile,
                    folder: str) -> bool:
    if not await asyncio.to_thread(library.exists, row.relative_path):
        return False   # gone from the library: the row (missing) keeps its old key, nothing to move
    # a row indexed without a hash is hashed now, so the copy is verified and a re-run finds it instead of copying again
    expected = row.content_hash or await asyncio.to_thread(library.sha256, row.relative_path)
    try:
        info = await asyncio.to_thread(_copy_in, library, history, row.relative_path, folder, expected)
    except ArtifactIntegrityError:
        logger.warning("job history migration: %s changed since it was indexed; left in the library", row.relative_path)
        return False
    old = row.relative_path
    row.relative_path = history_key(info.key)
    row.folder = folder_of(row.relative_path)
    row.size_bytes, row.mtime = info.size, info.mtime
    if not row.content_hash and info.sha256:
        row.content_hash = info.sha256
    await session.commit()                                       # the row points at the copy before the original goes
    await asyncio.to_thread(library.delete, old, missing_ok=True)
    return True


async def migrate_legacy(factory: async_sessionmaker) -> dict[str, int]:
    """Idempotent, at startup before the library scan: move earlier versions' per-job files into the job history store.
    Pack 3MFs (and anything else) under the library's `Job Pack 3MFs`, saved slices (`sliced_versions` files) and
    `<data>/closeout` snapshots. Each file is copied, hash-checked, its row repointed, then the original removed; a failure
    leaves that file where it was (logged) and the rest carry on."""
    library, history = get_library_store(), get_history_store()
    done = {"packs": 0, "slices": 0, "closeouts": 0}
    async with factory() as session:
        rows = (await session.execute(
            select(UploadedFile).where(UploadedFile.relative_path.startswith(f"{LEGACY_PACK_FOLDER}/")))).scalars().all()
        for row in rows:
            rest = row.relative_path[len(LEGACY_PACK_FOLDER) + 1:]
            try:
                if await _move_row(session, library, history, row, f"packs/{folder_of(rest).strip('/')}".rstrip("/")):
                    done["packs"] += 1
            except Exception:
                await session.rollback()
                logger.exception("job history migration: could not move %s", row.relative_path)
        versions = (await session.execute(
            select(UploadedFile, SlicedVersion.source_file_id).join(SlicedVersion, SlicedVersion.file_id == UploadedFile.id)
            .where(~UploadedFile.in_history()))).all()
        for row, source_id in versions:
            try:
                if await _move_row(session, library, history, row, f"{SLICES}/{source_id or 'unlinked'}"):
                    done["slices"] += 1
            except Exception:
                await session.rollback()
                logger.exception("job history migration: could not move saved slice %s", row.relative_path)
        done["closeouts"] = await _migrate_closeouts(session, history)
    _drop_empty_pack_folder()
    if any(done.values()):
        logger.info("job history migration moved %s", done)
    return done


async def _migrate_closeouts(session: AsyncSession, history: LocalDiskArtifactStore) -> int:
    legacy_root = config.get_app_data_dir() / "closeout"
    if not legacy_root.is_dir():
        return 0
    legacy = LocalDiskArtifactStore(legacy_root)
    moved = 0
    for info in await asyncio.to_thread(lambda: list(legacy.list("jobs"))):
        m = re.fullmatch(r"jobs/(\d+)/closeout\.svg", info.key)
        if m is None:
            continue
        job = await session.get(Job, int(m.group(1)))
        try:
            stored = await asyncio.to_thread(_closeout_in, legacy, info.key, int(m.group(1)))
            if job is not None and job.plate_closeout:
                job.plate_closeout = {**job.plate_closeout, "snapshot": True, "snapshot_key": stored.key,
                                      "snapshot_sha256": stored.sha256}
            await session.commit()
            await asyncio.to_thread(legacy.delete, info.key, missing_ok=True)
            moved += 1
        except Exception:
            await session.rollback()
            logger.exception("job history migration: could not move closeout snapshot %s", info.key)
    return moved


def _closeout_in(legacy: ArtifactStore, key: str, job_id: int) -> "Stored":
    """Copy a legacy closeout snapshot in, or find the copy an interrupted earlier run already made (same bytes in the
    job's closeout folder), so a re-run never appends a second one. Blocking."""
    from . import plate_closeout
    with legacy.open(key) as fh:
        data = fh.read()
    digest = hashlib.sha256(data).hexdigest()
    hist = plate_closeout.store()
    for existing in hist.list(plate_closeout.snapshot_folder(job_id)):
        if (existing.sha256 or hist.sha256(existing.key)) == digest:
            return Stored(existing.key, digest, existing.size)
    return plate_closeout.put_snapshot(job_id, data)


def _drop_empty_pack_folder() -> None:
    """The library's `Job Pack 3MFs` folder once nothing is left in it (its empty sub-folders too)."""
    root = config.get_library_dir() / LEGACY_PACK_FOLDER
    if not root.is_dir():
        return
    for d in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        try:
            d.rmdir()
        except OSError:
            pass
    try:
        root.rmdir()
    except OSError:
        pass


__all__ = ["HISTORY_PREFIX", "JobHistoryWriter", "Stored", "check", "matches", "migrate_legacy", "put_unique"]
