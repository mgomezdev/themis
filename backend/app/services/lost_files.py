"""Library entries whose file is gone from the disk: what hangs on each, which file could be it, and pointing it at that file.

A scan flags such an entry (`uploaded_files.missing`) and never deletes it. `repair` lets a person say "this is the file now": the
entry keeps its id, so its tags, jobs, projects, parts and slices stay, and takes over the path and bytes of another library file.
That file's own entry goes, and what hung on it moves to the repaired one. Also the report of files stored more than once."""
from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from collections.abc import Hashable, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import bindparam, delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..models import (
    FileLink, FileMachineEligibility, FileTag, Job, LibraryCatalogEntry, LibrarySourceRevision, Part, PartFile, PartWaiver,
    Project, ProjectItem, SlicedVersion, UploadedFile,
)
from . import part_library
from .artifact_store import ArtifactError, ArtifactStore
from .library_scanner import (
    ACTIVE_JOB_STATUSES, EMPTY_HASH, LibraryScanner, file_kind, fold, folder_of, fresh_content_hash, is_taken, paths_there, saved_view,
)

IN_THE_MACHINE = {JobStatus.SLICING, JobStatus.UPLOADING, JobStatus.PRINTING, JobStatus.PAUSED}   # these hold the file id outside the database
SUGGESTED = 5

# Every column that names a library file, by what `repair` does with it (a test compares them with the schema).
FOLLOWS: tuple[Any, ...] = (Job.uploaded_file_id, ProjectItem.file_id, Project.result_file_id, Part.default_file_id, SlicedVersion.source_file_id,
           LibraryCatalogEntry.cached_file_id, PartWaiver.file_id)                                     # any number per file: re-pointed
JOINS: tuple[Any, ...] = (FileTag.file_id, PartFile.file_id, FileLink.sliced_file_id, FileLink.model_file_id)   # sets: added, doubles go
OF_THE_BYTES: tuple[Any, ...] = (SlicedVersion.file_id, FileMachineEligibility.file_id, LibrarySourceRevision.file_id)   # say what the bytes are


class RepairError(ValueError):
    """The file can't stand for this entry (the message says why)."""


class RepairConflict(RepairError):
    """It could, but something is in the way."""


async def lost(session: AsyncSession) -> list[UploadedFile]:
    return list((await session.execute(select(UploadedFile).where(UploadedFile.in_library(), UploadedFile.missing.is_(True))
                                       .order_by(UploadedFile.folder, UploadedFile.original_filename, UploadedFile.id))).scalars())


async def unflag_returned(session: AsyncSession, store: ArtifactStore) -> None:
    """Entries whose own bytes are back where they were (a drive that was away) are not lost any more. Commits. The disk is read with
    no transaction open: thousands of files can come back at once, and nobody else could write meanwhile."""
    rows = [(r.id, r.relative_path, r.content_hash, r.size_bytes, r.mtime) for r in await lost(session)]
    if not rows:
        return
    there = await paths_there(session)

    def look() -> list[dict[str, Any]]:
        back = []
        for file_id, path, content_hash, size, mtime in rows:
            if is_taken(store, there, file_id, path):            # first: it saves reading another entry's file each time
                continue
            fresh = fresh_content_hash(store, path, content_hash, size, mtime)
            if fresh is None or not content_hash or fresh[0] != content_hash:
                continue
            there.setdefault(fold(path), []).append((file_id, path))
            back.append({"id_": file_id, "path_": path, "hash_": content_hash, "size_": fresh[1], "mtime_": fresh[2]})
        return back

    if back := await asyncio.to_thread(look):
        t = UploadedFile.__table__.c                             # only those that are still as they were read
        await (await session.connection()).execute(
            update(UploadedFile.__table__).where(t.id == bindparam("id_"), t.removed.is_(False), t.relative_path == bindparam("path_"),   # type: ignore[arg-type]
                                                 t.content_hash == bindparam("hash_"))
            .values(missing=False, size_bytes=bindparam("size_"), mtime=bindparam("mtime_")), back)
        await session.commit()


async def uses(session: AsyncSession, file_ids: Sequence[int]) -> dict[int, dict[str, int]]:
    """{file id: how many jobs, projects, parts, sliced versions and linked files hang on it}"""
    counted: dict[str, tuple[Any, Any]] = {
        "jobs": (Job.uploaded_file_id, Job.id), "projects": (ProjectItem.file_id, ProjectItem.project_id),
        "parts": (PartFile.file_id, PartFile.part_id), "sliced_versions": (SlicedVersion.source_file_id, SlicedVersion.id),
        "prints": (FileLink.sliced_file_id, FileLink.model_file_id), "printed_by": (FileLink.model_file_id, FileLink.sliced_file_id),
    }
    out: dict[int, dict[str, int]] = {i: dict.fromkeys(("jobs", "projects", "parts", "sliced_versions", "linked_files"), 0) for i in file_ids}
    for what, (file_id, thing) in counted.items():
        query = select(file_id, func.count(thing.distinct())).where(file_id.in_(file_ids)).group_by(file_id)
        if what in ("prints", "printed_by"):                     # not the files a person deleted
            query = query.join(UploadedFile, UploadedFile.id == thing).where(UploadedFile.removed.is_(False))
        for i, n in (await session.execute(query)).all():
            out[i]["linked_files" if what in ("prints", "printed_by") else what] += n
    return out


def _plain_name(name: str) -> str:
    """The name without case and without the number a copy gets: `Foot (2).STL` is `foot.stl`."""
    return re.sub(r" \(\d+\)(?=(\.gcode)?\.[^.]+$)", "", name.lower())


async def suggestions(session: AsyncSession, entries: Sequence[UploadedFile]) -> dict[int, list[tuple[UploadedFile, str]]]:
    """{entry id: [(library file, "same_content" | "same_name")]}, the same bytes first."""
    present = (await session.execute(select(UploadedFile).where(UploadedFile.in_library(), UploadedFile.missing.is_(False))
                                     .order_by(UploadedFile.folder, UploadedFile.id))).scalars().all()
    by_hash: dict[tuple[str, str], list[UploadedFile]] = {}
    by_name: dict[tuple[str, str], list[UploadedFile]] = {}
    for f in present:
        kind = file_kind(f.original_filename)
        if f.content_hash and f.content_hash != EMPTY_HASH:
            by_hash.setdefault((kind, f.content_hash), []).append(f)
        by_name.setdefault((kind, _plain_name(f.original_filename)), []).append(f)
    out: dict[int, list[tuple[UploadedFile, str]]] = {}
    for e in entries:
        kind = file_kind(e.original_filename)
        same = by_hash.get((kind, e.content_hash), [])
        named = [f for f in by_name.get((kind, _plain_name(e.original_filename)), []) if f not in same]
        out[e.id] = [(f, "same_content") for f in same][:SUGGESTED] + [(f, "same_name") for f in named][:SUGGESTED]
    return out


async def duplicates(session: AsyncSession, store: ArtifactStore) -> list[list[UploadedFile]]:
    """Library files with the same bytes in more than one place, the most wasted space first. Two names of one file (a link, or a
    disk that ignores case) are not two copies: deleting one would take the only one."""
    rows = (await session.execute(select(UploadedFile).where(
        UploadedFile.in_library(), UploadedFile.missing.is_(False), UploadedFile.content_hash.not_in(("", EMPTY_HASH)))
        .order_by(UploadedFile.folder, UploadedFile.original_filename, UploadedFile.id))).scalars().all()
    by_hash: dict[str, list[UploadedFile]] = {}
    for f in rows:
        by_hash.setdefault(f.content_hash, []).append(f)

    def places(files: list[UploadedFile]) -> list[UploadedFile]:
        found: dict[Hashable, UploadedFile] = {}
        for f in files:
            with contextlib.suppress(ArtifactError):             # gone since the last scan
                found.setdefault(store.identity(f.relative_path), f)
        return list(found.values())

    groups = [await asyncio.to_thread(places, g) for g in by_hash.values() if len(g) > 1]
    return sorted((g for g in groups if len(g) > 1), key=lambda g: -g[0].size_bytes * (len(g) - 1))


async def _refuse(session: AsyncSession, entry: UploadedFile, file: UploadedFile, changed: bool) -> None:
    busy = await session.scalar(select(Job.id).where(Job.uploaded_file_id == file.id, Job.status.in_(IN_THE_MACHINE)).limit(1))
    if busy:
        raise RepairConflict(f"Job #{busy} is using {file.original_filename} right now. Try again when it is done")
    if changed:                                                  # its history would say that it printed the other content
        sliced = await session.scalar(select(Job.id).where(Job.uploaded_file_id == entry.id, Job.status.in_(IN_THE_MACHINE | {JobStatus.SLICED})).limit(1))
        if sliced:
            raise RepairConflict(f"Job #{sliced} was sliced from the lost file and is not done, and {file.original_filename} has other content. "
                                 "Finish or cancel that job first")
    links = (await session.execute(select(PartFile.file_id, PartFile.target_kind, PartFile.target_ref, Part.id, Part.name)
                                   .join(Part, Part.id == PartFile.part_id).where(PartFile.file_id.in_((entry.id, file.id))))).all()
    for _, kind, ref, part, name in (x for x in links if x.file_id == entry.id):
        for _, kind2, ref2, part2, name2 in (x for x in links if x.file_id == file.id):
            if part != part2 and ((kind, ref) == (kind2, ref2) or part_library.whole_and_pieces((kind, kind2))):
                raise RepairConflict(f"{file.original_filename} is the part “{name2}”, and this lost file the part “{name}”. "
                                     "Unlink one of them first")
            if part == part2 and part_library.overlap((kind, kind2)):
                raise RepairConflict(f"{file.original_filename} and this lost file are both linked to the part “{name}”, but not to the "
                                     "same pieces of it. Unlink one of them first")


async def repair(session: AsyncSession, scanner: LibraryScanner, entry: UploadedFile, file: UploadedFile) -> int:
    """`entry` lost its file: from now on it is `file`, wherever that is, and `file`'s own row is gone (its id is returned, to clean
    up its thumbnails). The caller has checked that both are library files and that `file` is on the disk. Commits."""
    if file_kind(entry.original_filename) != file_kind(file.original_filename):
        raise RepairError(f"{file.original_filename} is another kind of file than {entry.original_filename}")
    fresh = await asyncio.to_thread(fresh_content_hash, scanner.library_store, file.relative_path, file.content_hash, file.size_bytes, file.mtime)
    if fresh is None:
        raise RepairConflict(f"{file.original_filename} is not on the disk")
    content_hash, size, mtime = fresh
    changed = content_hash != entry.content_hash
    entry_id, file_id = entry.id, file.id
    await _refuse(session, entry, file, changed)                          # before the slow part, and again below when nobody else can write
    was = file.relative_path
    try:                                                         # under names of their own: the entry's thumbnails stay if this is refused
        prefix = f"{uuid.uuid4().hex[:8]}-"
        plates = await asyncio.to_thread(scanner.parse_plates, file.relative_path, entry_id, prefix)
    except ArtifactError as e:
        raise RepairConflict(f"{file.original_filename} can't be read") from e
    # A saved view goes along when it shows these bytes: the file's own, else the entry's.
    view = (saved_view(file) if file.content_hash == content_hash else None) or (None if changed else saved_view(entry))
    if view:
        with contextlib.suppress(ArtifactError):                 # the picture is gone: no thumbnail, as for any STL
            plates[0]["thumbnail_path"] = await asyncio.to_thread(_copy_thumbnail, scanner, view, f"{entry_id}/thumbnails/{prefix}{Path(view).name}")
    old_thumbs, new_thumbs = [[p["thumbnail_path"] for p in ps or [] if p.get("thumbnail_path")] for ps in (entry.plates, plates)]
    try:
        await _take_over(session, scanner, entry, file, was, content_hash, size, mtime, plates, changed)
    except BaseException:
        await _drop_thumbnails(scanner, new_thumbs)
        raise
    await _drop_thumbnails(scanner, old_thumbs)
    return file_id


def _copy_thumbnail(scanner: LibraryScanner, key: str, to: str) -> str:
    with scanner.filecache_store.open(key) as png:
        scanner.filecache_store.put(to, png)
    return to


async def _drop_thumbnails(scanner: LibraryScanner, keys: list[str]) -> None:
    for key in keys:
        with contextlib.suppress(ArtifactError):
            await asyncio.to_thread(scanner.filecache_store.delete, key, missing_ok=True)


async def _take_over(session: AsyncSession, scanner: LibraryScanner, entry: UploadedFile, file: UploadedFile, was: str,
                     content_hash: str, size: int, mtime: float, plates: list[dict], changed: bool) -> None:
    """The database side of `repair`, in one transaction. `was`: the file's path when it was read."""
    entry_id, file_id, name = entry.id, file.id, file.original_filename
    async with part_library.write_lock:
        try:
            # The first write locks the database: a job that starts now either is seen by the check or sees the repaired entry.
            await session.execute(update(UploadedFile).where(UploadedFile.id == file_id).values(missing=UploadedFile.missing))
            # Both rows as they are now: a rename, a scan or another repair may have come in between.
            now = {r.id: r for r in (await session.execute(select(UploadedFile).where(UploadedFile.id.in_((entry_id, file_id)))
                                                           .execution_options(populate_existing=True))).scalars()}
            if (len(now) < 2 or not entry.missing or file.missing or file.relative_path != was   # deleting flags the row first, then takes the file
                    or not await asyncio.to_thread(scanner.library_store.exists, file.relative_path)):
                raise RepairConflict(f"{name} or the lost entry was just changed by someone else. Reload and try again")
            await _refuse(session, entry, file, changed)
            if changed:
                await scanner.detach_edited_version(entry, content_hash)
                await session.flush()
                await session.execute(update(Job).where(Job.uploaded_file_id == entry_id, Job.status.in_(ACTIVE_JOB_STATUSES))
                                      .values(eligibility_confirmed=False))
            await _hand_over_facts(session, entry, file, changed)
            for column in FOLLOWS:
                await session.execute(update(column.class_).where(column == file_id).values({column.key: entry_id}))
            for column in JOINS:                                 # one the entry has already stays behind and goes with the row
                await session.execute(update(column.class_).where(column == file_id).values({column.key: entry_id}).prefix_with("OR IGNORE"))
            entry.relative_path, entry.folder, entry.original_filename = file.relative_path, folder_of(file.relative_path), Path(file.relative_path).name
            entry.content_hash, entry.size_bytes, entry.mtime, entry.plates = content_hash, size, mtime, plates
            entry.missing = entry.removed = False
            if changed:
                entry.pack_recipe_hash = file.pack_recipe_hash
            await session.flush()
            await session.execute(delete(UploadedFile).where(UploadedFile.id == file_id))
            await session.commit()
        except IntegrityError as e:                              # something new points at the file since the check
            await session.rollback()
            raise RepairConflict(f"{name} was just changed by someone else. Reload and try again") from e
        except BaseException:
            await session.rollback()
            raise
    session.expire_all()


async def _hand_over_facts(session: AsyncSession, entry: UploadedFile, file: UploadedFile, changed: bool) -> None:
    """What is said of the bytes themselves. Other bytes: the file's facts replace the entry's. The same: the entry's stay, and what
    only the file's row knows is added."""
    entry_id, file_id = entry.id, file.id
    version, its_version = [await session.scalar(select(SlicedVersion.id).where(SlicedVersion.file_id == i)) for i in (entry_id, file_id)]
    if its_version is not None:
        sources = dict((await session.execute(select(SlicedVersion.id, SlicedVersion.source_file_id).where(
            SlicedVersion.id.in_((version or its_version, its_version))))).tuples().all())
        # One version per file: the new one for other bytes, and for the same bytes the one that knows its model.
        if version is not None and (changed or (sources[version] is None and sources[its_version] is not None)):
            if not changed:
                await session.execute(update(Job).where(Job.sliced_version_id == version).values(sliced_version_id=its_version))
            await session.execute(delete(SlicedVersion).where(SlicedVersion.id == version))
            version = None
        if version is None:
            await session.execute(update(SlicedVersion).where(SlicedVersion.id == its_version).values(file_id=entry_id))
        else:
            await session.execute(update(Job).where(Job.sliced_version_id == its_version).values(sliced_version_id=version))
    if changed or (file.eligibility_known and not entry.eligibility_known):
        await session.execute(delete(FileMachineEligibility).where(FileMachineEligibility.file_id == entry_id))
        await session.execute(update(FileMachineEligibility).where(FileMachineEligibility.file_id == file_id).values(file_id=entry_id))
        entry.eligibility_known = file.eligibility_known
    if await session.scalar(select(LibrarySourceRevision.file_id).where(LibrarySourceRevision.file_id == file_id)) is not None:
        if changed:
            await session.execute(delete(LibrarySourceRevision).where(LibrarySourceRevision.file_id == entry_id))
        await session.execute(update(LibrarySourceRevision).where(LibrarySourceRevision.file_id == file_id)
                              .values(file_id=entry_id).prefix_with("OR IGNORE"))
