"""Library entries whose file is gone from the disk: what hangs on each, which file could be it, and pointing it at that file.

A scan flags such an entry (`uploaded_files.missing`) and never deletes it. `repair` lets a person say "this is the file now": the
entry keeps its id, so its tags, jobs, projects, parts and slices stay, and takes over the path and bytes of another library file.
That file's own entry goes, and what hung on it moves to the repaired one. Also the report of files stored more than once."""
from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..models import (
    FileLink, FileMachineEligibility, FileTag, Job, LibraryCatalogEntry, LibrarySourceRevision, Part, PartFile, PartWaiver,
    Project, ProjectItem, SlicedVersion, UploadedFile,
)
from . import part_library
from .library_scanner import ACTIVE_JOB_STATUSES, LibraryScanner, file_kind, folder_of, fresh_content_hash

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


async def uses(session: AsyncSession, file_ids: Sequence[int]) -> dict[int, dict[str, int]]:
    """{file id: how many jobs, projects, parts, sliced versions and linked files hang on it}"""
    counted: dict[str, tuple[Any, Any]] = {
        "jobs": (Job.uploaded_file_id, Job.id), "projects": (ProjectItem.file_id, ProjectItem.project_id),
        "parts": (PartFile.file_id, PartFile.part_id), "sliced_versions": (SlicedVersion.source_file_id, SlicedVersion.id),
        "prints": (FileLink.sliced_file_id, FileLink.model_file_id), "printed_by": (FileLink.model_file_id, FileLink.sliced_file_id),
    }
    out: dict[int, dict[str, int]] = {i: dict.fromkeys(("jobs", "projects", "parts", "sliced_versions", "linked_files"), 0) for i in file_ids}
    for what, (file_id, thing) in counted.items():
        for i, n in (await session.execute(select(file_id, func.count(thing.distinct())).where(file_id.in_(file_ids))
                                           .group_by(file_id))).all():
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
        if f.content_hash:
            by_hash.setdefault((kind, f.content_hash), []).append(f)
        by_name.setdefault((kind, _plain_name(f.original_filename)), []).append(f)
    out: dict[int, list[tuple[UploadedFile, str]]] = {}
    for e in entries:
        kind = file_kind(e.original_filename)
        same = by_hash.get((kind, e.content_hash), [])
        named = [f for f in by_name.get((kind, _plain_name(e.original_filename)), []) if f not in same]
        out[e.id] = [(f, "same_content") for f in same][:SUGGESTED] + [(f, "same_name") for f in named][:SUGGESTED]
    return out


async def duplicates(session: AsyncSession) -> list[list[UploadedFile]]:
    """Library files with the same bytes at more than one path, the most wasted space first."""
    rows = (await session.execute(select(UploadedFile).where(
        UploadedFile.in_library(), UploadedFile.missing.is_(False), UploadedFile.content_hash != "")
        .order_by(UploadedFile.folder, UploadedFile.original_filename, UploadedFile.id))).scalars().all()
    groups: dict[str, dict[str, UploadedFile]] = {}
    for f in rows:
        groups.setdefault(f.content_hash, {}).setdefault(f.relative_path, f)
    return sorted((list(g.values()) for g in groups.values() if len(g) > 1), key=lambda g: -g[0].size_bytes * (len(g) - 1))


async def _refuse(session: AsyncSession, entry: UploadedFile, file: UploadedFile) -> None:
    busy = await session.scalar(select(Job.id).where(Job.uploaded_file_id == file.id, Job.status.in_(IN_THE_MACHINE)).limit(1))
    if busy:
        raise RepairConflict(f"Job #{busy} is using {file.original_filename} right now. Try again when it is done")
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
    await _refuse(session, entry, file)                          # before the slow part, and again below when nobody else can write
    plates = await asyncio.to_thread(scanner.parse_plates, file.relative_path, entry_id)

    async with part_library.write_lock:
        try:
            # The first write locks the database: a job that starts now either is seen by the check or sees the repaired entry.
            await session.execute(update(UploadedFile).where(UploadedFile.id == file_id).values(missing=False))
            await _refuse(session, entry, file)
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
            raise RepairConflict(f"{file.original_filename} was just changed by someone else. Reload and try again") from e
        except BaseException:
            await session.rollback()
            raise
    session.expire_all()
    return file_id


async def _hand_over_facts(session: AsyncSession, entry: UploadedFile, file: UploadedFile, changed: bool) -> None:
    """What is said of the bytes themselves. Other bytes: the file's facts replace the entry's. The same: the entry's stay, and what
    only the file's row knows is added."""
    entry_id, file_id = entry.id, file.id
    version, its_version = [await session.scalar(select(SlicedVersion.id).where(SlicedVersion.file_id == i)) for i in (entry_id, file_id)]
    if its_version is not None:
        if version is not None and changed:                      # one version per file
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
