from __future__ import annotations
import base64
import binascii
import asyncio
import logging
import re
import tempfile
import unicodedata

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from weakref import WeakKeyDictionary

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import UploadedFile
from .artifact_store import (
    ArtifactError, ArtifactInfo, ArtifactStore, InvalidArtifactKey, LocalDiskArtifactStore,
)
from .providers.slicing import get_format_provider
from .three_mf_parser import parse_sliced_archive, parse_three_mf, PlateInfo
from ..enums import JobStatus

logger = logging.getLogger(__name__)

_scan_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()

MODEL_EXTS = {".3mf", ".stl", ".gcode"}
SLICED_ARCHIVE_SUFFIX = ".gcode.3mf"   # Bambu's sliced archive: ends in .3mf but is NOT a sliceable model (BIZ-190)


def file_kind(name: str | None) -> str:
    """`gcode_3mf` (sliced archive), `gcode`, `stl` or `3mf`. The sliced-archive check must come before the
    plain `.3mf` one — it shares the suffix."""
    lower = (name or "").lower()
    if lower.endswith(SLICED_ARCHIVE_SUFFIX):
        return "gcode_3mf"
    if lower.endswith(".gcode"):
        return "gcode"
    if lower.endswith(".stl"):
        return "stl"
    return "3mf"


def is_presliced_name(name: str | None) -> bool:
    return file_kind(name) in ("gcode", "gcode_3mf")


def presliced_suffix(name: str | None) -> str:
    """The full extension of a pre-sliced file (`.gcode.3mf` or `.gcode`), for naming copies of it."""
    return SLICED_ARCHIVE_SUFFIX if file_kind(name) == "gcode_3mf" else ".gcode"


def is_presliced_file(uploaded_file: UploadedFile | None) -> bool:
    """A pre-sliced file (.gcode or a .gcode.3mf sliced archive): jobs on it skip slicing and are printed as-is
    (BIZ-188, BIZ-190)."""
    return bool(uploaded_file) and is_presliced_name(uploaded_file.original_filename)
# Statuses where a job still needs its source file present.
ACTIVE_JOB_STATUSES = {JobStatus.QUEUED, JobStatus.SLICING, JobStatus.UPLOADING, JobStatus.PRINTING, JobStatus.PAUSED, JobStatus.BLOCKED}


def sha256_file(path: Path) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def folder_of(relative_path: str) -> str:
    parent = Path(relative_path).parent.as_posix()
    return "/" if parent == "." else "/" + parent


def content_changed(info: ArtifactInfo, row_hash: str, row_size: int, row_mtime: float) -> bool:
    """Has the stored artifact changed since the indexed row was written? The change token is the backend's own: a content
    hash on `info` when it supplies one (a remote listing's checksum/etag, compared to the indexed hash), otherwise size +
    mtime (local disk, where hashing is a full read). An unhashed row (empty `row_hash`) is always changed (BIZ-286)."""
    if not row_hash:
        return True
    if info.sha256 is not None:
        return info.sha256 != row_hash
    return info.size != row_size or info.mtime != row_mtime


def fresh_content_hash(store: ArtifactStore, key: str, row_hash: str, row_size: int, row_mtime: float) -> tuple[str, int, float] | None:
    """`(hash, size, mtime)` of the artifact as it is in the store NOW — re-hashed only when `content_changed` says it moved
    on from the indexed row (the index is refreshed by rescans, not a watcher, so a file overwritten in place keeps a stale
    hash until then). None if the artifact is gone or unreadable. Blocking: call via asyncio.to_thread."""
    try:
        info = store.stat(key)
        if not content_changed(info, row_hash, row_size, row_mtime):
            return row_hash, row_size, row_mtime
        return (info.sha256 or store.sha256(key)), info.size, info.mtime
    except ArtifactError:   # absent, bad key, backend I/O: same as the file being gone
        return None


async def refresh_content_hash(row: UploadedFile, store: ArtifactStore) -> bool:
    """Bring `row`'s content_hash/size/mtime up to date with the stored artifact (caller commits). True if it changed.
    A job history file (BIZ-441) is never re-hashed into the row: bytes that differ from the saved hash flag it `damaged`
    instead (True, so the caller commits the flag), and its recorded hash stays the truth."""
    fresh = await asyncio.to_thread(
        fresh_content_hash, store, row.relative_path, row.content_hash, row.size_bytes, row.mtime)
    if fresh is None or fresh == (row.content_hash, row.size_bytes, row.mtime):
        return False
    from .library_store import is_history_key
    if is_history_key(row.relative_path):
        if fresh[0] == row.content_hash:
            row.size_bytes, row.mtime = fresh[1], fresh[2]   # touched, same bytes
            return True
        if not row.damaged:
            logger.warning("job history file %s (%s) no longer matches its saved hash: flagged damaged", row.id,
                           row.relative_path)
        row.damaged = True
        return True
    row.content_hash, row.size_bytes, row.mtime = fresh
    return True


def extract_gcode_thumbnail(path: Path, dest: Path, head_bytes: int = 2_000_000) -> Path | None:
    """The largest PNG preview OrcaSlicer/PrusaSlicer embed in a gcode header (`; thumbnail begin WxH LEN` … base64 …
    `; thumbnail end`), written to `dest`; None if the file has none."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(head_bytes)
    except OSError:
        return None
    best: tuple[int, bytes] | None = None
    for m in re.finditer(rb"^; thumbnail begin (\d+)x(\d+) \d+\s*$(.*?)^; thumbnail end", head, re.M | re.S):
        data = b"".join(line.lstrip(b"; ").strip() for line in m.group(3).splitlines())
        try:
            png = base64.b64decode(data, validate=False)
        except (ValueError, binascii.Error):
            continue
        area = int(m.group(1)) * int(m.group(2))
        if png.startswith(b"\x89PNG") and (best is None or area > best[0]):
            best = (area, png)
    if best is None:
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(best[1])
    return dest


def library_abs_path(library_dir: Path, relative_path: str) -> Path:
    """Resolve a library-relative path to an absolute one under the *current* library
    root. Absolute paths are never persisted for library files — `library_dir` differs
    between local dev (repo `data/`) and the container (`/data`), so a path written by
    one would silently 404 read back in the other. `relative_path` is the only portable
    pointer; this is where it becomes a real filesystem path, fresh, every time."""
    return library_dir / relative_path


def name_candidates(filename: str) -> Iterator[str]:
    """`filename`, then `stem (2).ext`, `stem (3).ext`, ... (endless). The collision policy shared by path- and store-based callers."""
    yield filename
    # A sliced archive's suffix is the whole `.gcode.3mf`: splitting at the last dot would give "x (2).3mf" —
    # a name that reads back as a sliceable model (BIZ-190).
    if file_kind(filename) == "gcode_3mf":
        suffix = filename[-len(SLICED_ARCHIVE_SUFFIX):]
        stem = filename[: -len(SLICED_ARCHIVE_SUFFIX)]
    else:
        stem, suffix = Path(filename).stem, Path(filename).suffix
    n = 2
    while True:
        yield f"{stem} ({n}){suffix}"
        n += 1


EMPTY_HASH = hashlib.sha256(b"").hexdigest()


def fold(path: str) -> str:
    """`path` as a disk that ignores case (and how an accent is written) sees it. Equal is only a hint: ask `same_artifact`."""
    return unicodedata.normalize("NFC", path.casefold())


def same_artifact(store: ArtifactStore, key: str, other: str) -> bool:
    """Are these two names of one file (a disk that ignores case, a link)? Blocking."""
    try:
        return store.identity(key) == store.identity(other)
    except ArtifactError:
        return False


async def paths_there(session: AsyncSession) -> dict[str, list[tuple[int, str]]]:
    """`(id, path)` of the entries that aren't missing, by folded path."""
    found: dict[str, list[tuple[int, str]]] = {}
    for i, path in (await session.execute(select(UploadedFile.id, UploadedFile.relative_path).where(UploadedFile.missing.is_(False)))).all():
        found.setdefault(fold(path), []).append((i, path))
    return found


def is_taken(store: ArtifactStore, there: dict[str, list[tuple[int, str]]], file_id: int, path: str) -> bool:
    """Is the file at `path` that of another entry, under this name or another spelling of it? Blocking."""
    return any(i != file_id and (p == path or same_artifact(store, p, path)) for i, p in there.get(fold(path), ()))


def best_match(rows: list[UploadedFile], name: str) -> UploadedFile | None:
    """Which of these entries, all of the same bytes, a file called `name` is: one of its kind, best with its name, a removed one last."""
    if rows and rows[0].content_hash == EMPTY_HASH:              # every empty file is "the same": that says nothing
        return None
    same_kind = [r for r in rows if file_kind(r.original_filename) == file_kind(name)]
    return min(same_kind, key=lambda r: (r.removed, r.original_filename.lower() != name.lower(), r.id), default=None)


def saved_view(row: UploadedFile) -> str | None:
    """Filecache key of the thumbnail a person saved for an STL (`POST /files/{id}/thumbnail`): parsing the file can't bring it back."""
    return row.plates[0].get("thumbnail_path") if row.plates and file_kind(row.original_filename) == "stl" else None


@dataclass
class ParsedPlates:
    """What the parsers read from one artifact, its thumbnails still in a scratch dir: `publish_plates` stores them. Close it."""
    plates: list[PlateInfo]
    scratch: tempfile.TemporaryDirectory[str]

    def close(self) -> None:
        self.scratch.cleanup()


class LibraryScanner:
    """Indexes the library into `uploaded_files`. Reads bytes only through the library `ArtifactStore` (list/stat/sha256) and
    its parsers through `materialize`; thumbnails are published to the filecache store (BIZ-286). By default the stores are
    the local-disk ones under `library_dir` / `filecache_dir`; tests (and a future backend) may inject others."""

    def __init__(self, session: AsyncSession, library_dir: Path, filecache_dir: Path, *,
                 library_store: ArtifactStore | None = None, filecache_store: ArtifactStore | None = None) -> None:
        self.session = session
        self.library_dir = Path(library_dir)
        self.filecache_dir = Path(filecache_dir)
        self.library_store = library_store or LocalDiskArtifactStore(self.library_dir, prune_empty=False)
        self.filecache_store = filecache_store or LocalDiskArtifactStore(self.filecache_dir)

    # ---- path helpers ----
    @staticmethod
    def unique_path(folder_abs: Path, filename: str) -> Path:
        for name in name_candidates(filename):
            candidate = folder_abs / name
            if not candidate.exists():
                return candidate
        raise AssertionError("unreachable")   # name_candidates never ends

    # ---- plate/thumbnail caching ----
    def parse_plates(self, key: str, file_id: int, prefix: str = "") -> list[dict]:
        """Plates of the library artifact `key`. The parsers read a path, so the artifact is materialized; the thumbnails they
        extract land in a scratch dir and are published to the filecache as `<file_id>/thumbnails/<name>`, and each plate's
        `thumbnail_path` is that filecache **key** (None when the plate has no PNG). `prefix` goes before the names, for thumbnails
        that must not replace the ones there yet. Blocking: call from a worker thread."""
        return self.publish_plates(self.read_plates(key), file_id, prefix)

    def read_plates(self, key: str) -> ParsedPlates:
        """The slow half of `parse_plates`, which needs no row: run it before the first database write, so that no other writer
        waits for a big model to be parsed. Blocking."""
        scratch = tempfile.TemporaryDirectory(prefix="themis-thumbs-")
        try:
            with self.library_store.materialize(key) as local:
                return ParsedPlates(self._parse_local(Path(local), Path(scratch.name)), scratch)
        except BaseException:
            scratch.cleanup()
            raise

    def publish_plates(self, parsed: ParsedPlates, file_id: int, prefix: str = "") -> list[dict]:
        """The quick half: store the thumbnails under the row's id, and close `parsed`. Blocking."""
        try:
            plates = []
            for p in parsed.plates:
                thumb = None
                if p.thumbnail_path:
                    thumb = f"{file_id}/thumbnails/{prefix}{Path(p.thumbnail_path).name}"
                    self.filecache_store.put_file(thumb, p.thumbnail_path, overwrite=True)
                plates.append({"plate_number": p.plate_number, "thumbnail_path": thumb,
                               "estimated_time": p.estimated_time, "filament_g": p.filament_g})
            return plates
        finally:
            parsed.close()

    @staticmethod
    def _parse_local(abs_path: Path, thumb_dir: Path) -> list[PlateInfo]:
        kind = file_kind(abs_path.name)
        if kind == "gcode_3mf":
            return parse_sliced_archive(str(abs_path), thumbnail_dir=str(thumb_dir))
        if kind == "3mf":
            return parse_three_mf(str(abs_path), thumbnail_dir=str(thumb_dir))
        if kind == "gcode":
            est = get_format_provider().parse_estimates(str(abs_path))
            grams, secs = est.grams, est.seconds
            thumb = extract_gcode_thumbnail(abs_path, thumb_dir / "plate_1.png")
            return [PlateInfo(plate_number=1, thumbnail_path=str(thumb) if thumb else None,
                              estimated_time=secs or 0, filament_g=grams or 0.0)]
        return [PlateInfo(plate_number=1, thumbnail_path=None, estimated_time=0, filament_g=0.0)]

    async def detach_edited_version(self, row: UploadedFile, new_hash: str) -> None:
        """A cached gcode edited on disk is no longer what was sliced: drop its link to the model (it stays a plain
        library file) so it is never offered or reused as that model's version (BIZ-195)."""
        from ..models import SlicedVersion   # local: keep the module's import surface small
        from . import slice_cache
        version = (await self.session.execute(
            select(SlicedVersion).where(SlicedVersion.file_id == row.id))).scalar_one_or_none()
        if version is not None and version.source_file_id is not None:
            slice_cache.log_event("version_detached", sliced_version_id=version.id, cached_file_id=row.id,
                                  source_file_id=version.source_file_id, cached_file_hash=row.content_hash,
                                  new_file_hash=new_hash, reason="file_edited")
            version.source_file_id = None

    def _unlisted_but_present(self, rel: str) -> bool:
        """True for a row whose file exists although the store did not list it. `list()` leaves out names the store refuses
        (backslash keys, symlinks leaving the root), and those must not be deleted or flagged missing just because the
        store cannot serve them. Only local disk has such files; a backend that cannot stat the key reports absent."""
        try:
            return self.library_store.exists(rel)
        except InvalidArtifactKey:
            return (self.library_dir / rel).is_file()

    async def _still_there(self, row: UploadedFile) -> bool:
        """Is the file at `row`'s path its own? What stands where a lost file was is that file only with its bytes."""
        if not row.missing:
            return await asyncio.to_thread(self._unlisted_but_present, row.relative_path)
        fresh = await asyncio.to_thread(fresh_content_hash, self.library_store, row.relative_path, row.content_hash, row.size_bytes, row.mtime)
        return fresh is not None and fresh[0] == row.content_hash

    async def without_file(self, content_hash: str, name: str) -> UploadedFile | None:
        """The library entry that lost a file with these bytes: one with this name first, one a person removed last. None when every
        entry with these bytes has its file."""
        rows = (await self.session.execute(select(UploadedFile).where(
            UploadedFile.content_hash == content_hash, ~UploadedFile.in_history()).order_by(UploadedFile.id))).scalars().all()
        return best_match([r for r in rows if not await self._still_there(r)], name)

    def place(self, row: UploadedFile, key: str, size: int, mtime: float) -> None:
        """`row`'s own bytes are at `key`: the entry goes where its file went, and by the name it has there."""
        row.relative_path, row.folder, row.original_filename = key, folder_of(key), Path(key).name
        row.size_bytes, row.mtime, row.missing, row.removed = size, mtime, False, False

    async def refresh(self, row: UploadedFile, content_hash: str, size: int, mtime: float, parsed: ParsedPlates | None = None) -> None:
        """The file at `row`'s path is there, with these bytes: the row, and all that is linked to it, now stands for them. A file
        that can't be read raises (`ArtifactError`) and leaves the row as it was. `parsed`: its plates, when the caller has read
        them already."""
        plates = (await asyncio.to_thread(self.parse_plates, row.relative_path, row.id) if parsed is None
                  else await asyncio.to_thread(self.publish_plates, parsed, row.id))
        if row.content_hash and content_hash != row.content_hash:
            await self.detach_edited_version(row, content_hash)
        elif row.content_hash and (view := saved_view(row)):     # the same model: the picture a person took of it stays
            plates[0]["thumbnail_path"] = view
        row.content_hash, row.size_bytes, row.mtime, row.missing = content_hash, size, mtime, False
        row.removed, row.plates = False, plates

    # ---- the scan ----
    async def scan(self) -> dict:
        """One scan at a time: two over the same files would each add a new file, as two entries."""
        async with _scan_locks.setdefault(asyncio.get_running_loop(), asyncio.Lock()):
            return await self._scan()

    async def _scan(self) -> dict:
        """Bring the index up to date with the disk. Never deletes an entry: one whose file is nowhere is flagged `missing`, with all
        that hangs on it, and is matched again by checksum when its file turns up, in this scan or a later one."""
        summary = {"added": 0, "moved": 0, "missing": 0}
        # Job history files (BIZ-441) are not library files: a scan never re-links or flags them.
        rows = (await self.session.execute(select(UploadedFile).where(~UploadedFile.in_history()))).scalars().all()
        # One row per path. Where an old, missing row shares the path of a file that is there, the file is the other row's.
        by_path = {r.relative_path: r for r in sorted(rows, key=lambda r: not r.missing)}
        by_hash: dict[str, list[UploadedFile]] = {}
        for r in rows:
            if r.content_hash:
                by_hash.setdefault(r.content_hash, []).append(r)
        store = self.library_store
        listing = await asyncio.to_thread(lambda: [i for i in store.list() if Path(i.key).suffix.lower() in MODEL_EXTS])
        listed = {info.key for info in listing}
        by_folded = {fold(info.key): info.key for info in listing}

        # On a disk that ignores case, `Foot.stl` renamed `foot.stl` is still there under its old name: one file, one entry.
        for row in rows:
            now = by_folded.get(fold(row.relative_path))
            if (now and row.relative_path not in listed and now not in by_path and by_path.get(row.relative_path) is row
                    and await asyncio.to_thread(same_artifact, store, row.relative_path, now)):
                del by_path[row.relative_path]
                row.relative_path, row.folder, row.original_filename = now, folder_of(now), Path(now).name
                by_path[now] = row
                summary["moved"] += 1

        async def has_file(row: UploadedFile) -> bool:
            if by_path.get(row.relative_path) is not row:
                return False
            now = by_folded.get(fold(row.relative_path))         # the other name of a file that has its own entry
            if (now and row.relative_path not in listed and by_path.get(now) is not None
                    and await asyncio.to_thread(same_artifact, store, row.relative_path, now)):
                return False
            # Present on disk but not listed: not a listable key (e.g. a symlink out of the root). The entry stays as it is.
            return (row.relative_path in listed and not row.missing) or await self._still_there(row)

        digests: dict[str, str] = {}
        unreadable: set[str] = set()

        async def claim(info: ArtifactInfo) -> None:
            """A new file, or one where a lost file was: it belongs to the entry that lost these very bytes, if there is one."""
            rel = info.key
            row = by_path.get(rel)
            if row is not None and not (row.missing and content_changed(info, row.content_hash, row.size_bytes, row.mtime)):
                return
            digest = digests[rel] = info.sha256 or await asyncio.to_thread(store.sha256, rel)
            if row is not None and digest == row.content_hash:
                return
            moved = best_match([r for r in by_hash.get(digest, []) if not await has_file(r)], Path(rel).name)
            if moved is None or (row is not None and moved.removed):
                return
            if by_path.get(moved.relative_path) is moved:
                del by_path[moved.relative_path]
            self.place(moved, rel, info.size, info.mtime)
            by_path[rel] = moved
            summary["moved"] += 1

        async def index(info: ArtifactInfo) -> None:
            rel = info.key
            row = by_path.get(rel)
            if row is not None and not content_changed(info, row.content_hash, row.size_bytes, row.mtime):
                row.missing = row.removed = False
                return
            digest = digests.get(rel) or info.sha256 or await asyncio.to_thread(store.sha256, rel)
            if row is not None:
                await self.refresh(row, digest, info.size, info.mtime)
                return

            # Genuinely new file.
            record = UploadedFile(
                original_filename=Path(rel).name,
                relative_path=rel,
                folder=folder_of(rel),
                size_bytes=info.size,
                content_hash=digest,
                mtime=info.mtime,
                plates=[],
                missing=False,
                uploaded_at=datetime.now(timezone.utc).isoformat(),
            )
            parsed = await asyncio.to_thread(self.read_plates, rel)     # before the write: a file that can't be read adds no entry
            if (await self.session.execute(select(UploadedFile.id).where(UploadedFile.relative_path == rel).limit(1))).first():
                return                                          # an upload added it while this scan was on its way here
            self.session.add(record)
            await self.session.flush()  # assign id for thumbnail dir
            try:
                record.plates = await asyncio.to_thread(self.publish_plates, parsed, record.id)
            except ArtifactError:
                await self.session.delete(record)                # not half an entry: the next scan tries again
                raise
            by_path[rel] = record
            summary["added"] += 1

        # First every lost entry goes to its own bytes, wherever they are; only then does one take what is now at its old path.
        for step in (claim, index):
            for info in listing:
                if info.key in unreadable:
                    continue
                try:
                    await step(info)
                except ArtifactError:                            # one file that can't be read (rights, a bad disk) must not stop the scan
                    logger.exception("library scan: %r can't be read, left as it is", info.key)
                    unreadable.add(info.key)
                # Each file is a step of its own: what it changed is saved before the next one is read, because hashing and parsing a
                # big library takes minutes and nothing else in Themis can write while this session holds unsaved changes.
                await self.session.commit()

        for row in rows:
            if not await has_file(row):
                row.missing = True
                summary["missing"] += not row.removed

        await self.session.commit()
        return summary


async def migrate_legacy_uploads(session: AsyncSession, data_dir: Path | str, library_dir: Path | str, filecache_dir: Path | str) -> int:
    """One-time, idempotent: move pre-library uploads under <data>/uploads/<uuid>/
    into <library>/Job Uploads/ and backfill index columns. Returns count moved."""
    data_dir, library_dir = Path(data_dir), Path(library_dir)
    sentinel = library_dir / ".legacy_migrated"
    if sentinel.exists():
        return 0
    job_uploads = library_dir / "Job Uploads"
    job_uploads.mkdir(parents=True, exist_ok=True)
    moved = 0
    rows = (await session.execute(select(UploadedFile))).scalars().all()
    uploads_root = (data_dir / "uploads").resolve()
    for row in rows:
        if row.relative_path:  # already indexed/migrated
            continue
        src = Path(row.stored_path)
        try:
            inside_uploads = uploads_root in src.resolve().parents
        except OSError:
            inside_uploads = False
        if not (src.exists() and inside_uploads):
            continue
        dest = LibraryScanner.unique_path(job_uploads, row.original_filename or src.name)
        try:
            src.replace(dest)
        except OSError:
            continue
        rel = dest.relative_to(library_dir).as_posix()
        stat = dest.stat()
        row.stored_path = ""  # migrated: relative_path is now authoritative
        row.relative_path = rel
        row.folder = folder_of(rel)
        row.size_bytes = stat.st_size
        row.content_hash = sha256_file(dest)
        row.mtime = stat.st_mtime
        # Relocate any existing thumbnails into the filecache for this id.
        old_thumbs = src.parent / "thumbnails"
        if old_thumbs.is_dir():
            new_thumbs = Path(filecache_dir) / str(row.id) / "thumbnails"
            new_thumbs.mkdir(parents=True, exist_ok=True)
            for t in old_thumbs.glob("*"):
                try:
                    t.replace(new_thumbs / t.name)
                except OSError:
                    pass
        moved += 1
    await session.commit()
    sentinel.write_text("done")
    return moved
