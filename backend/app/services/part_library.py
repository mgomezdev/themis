"""The part library: things a person prints, buys or assembles, kept apart from the files that make them.

A part needs no file. A printed part can have any number (`part_files`), one of them the default; an assembly is made of other
parts (`part_components`), nested if wanted. `contents()` is what choosing a part means: every printed and purchased part in it,
with quantities, and for each printed one the file to use. Design: docs/superpowers/plans/2026-12-23-part-library.md."""
from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, exists, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import FileId, PartId
from ..models import Part, PartComponent, PartFile, ProjectItem, ProjectPart, UploadedFile
from .file_targets import TargetError, TargetResolver
from .library_scanner import MODEL_EXTS, file_kind

PRINTED, PURCHASED, ASSEMBLY = "printed", "purchased", "assembly"

# One change at a time: a check (no loop, the kind fits the links, the name is free) must still hold when its save lands.
write_lock = asyncio.Lock()


class PartError(ValueError):
    """The change can't be made (the message says why)."""


class PartConflict(PartError):
    """It clashes with what the library already holds."""


@dataclass(frozen=True)
class FileLinkIn:
    file_id: FileId
    kind: str = "file"
    ref: str | None = None


def clean_name(name: str) -> str:
    """One line without stray spaces; '' when nothing in it can be seen."""
    name = " ".join(name.encode("utf-8", "ignore").decode().split())
    return name if any(c.isprintable() and not c.isspace() for c in name) else ""


def name_key(name: str) -> str:
    return clean_name(name).casefold()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def in_file_order(rows: Iterable[PartFile]) -> list[PartFile]:
    """The whole file first, then plates by number, then objects."""
    order = {"file": 0, "3mf_plate": 1, "3mf_object": 2}
    return sorted(rows, key=lambda r: (order.get(r.target_kind, 9), int(r.target_ref) if r.target_ref.isdigit() else 0, r.target_ref))


# ---------- parts ----------

async def by_name(session: AsyncSession, name: str) -> Part | None:
    return (await session.execute(select(Part).where(Part.name_key == name_key(name)))).scalar_one_or_none()


async def save(session: AsyncSession, part: Part) -> Part:
    """Commit a new or changed part. Raises `PartError` for a blank name or a default that isn't one of its files, `PartConflict`
    for a name in use or a kind its links don't fit."""
    async with write_lock:
        return await _save(session, part)


async def _save(session: AsyncSession, part: Part) -> Part:
    part.name = clean_name(part.name)
    if not part.name:
        raise PartError("A part needs a name")
    part.name_key = name_key(part.name)
    part.updated_at = now_iso()
    with session.no_autoflush:
        if part.id is not None:
            await _kind_now(session, part)                       # it is still there
            if part.kind != PRINTED and await session.scalar(select(exists().where(PartFile.part_id == part.id))):
                raise PartConflict(f"“{part.name}” has files, so it is a printed part. Unlink them first")
            if part.kind != ASSEMBLY and await session.scalar(select(exists().where(PartComponent.assembly_id == part.id))):
                raise PartConflict(f"“{part.name}” is made of other parts, so it is an assembly. Take them out first")
        if part.default_file_id is not None and not await session.scalar(
                select(exists().where(PartFile.part_id == part.id, PartFile.file_id == part.default_file_id))):
            raise PartError("The default file must be one of the part's files")
        taken = await by_name(session, part.name)
        if taken is not None and taken.id != part.id:
            raise PartConflict(f"There is already a part named “{taken.name}”")
    session.add(part)
    try:
        await session.commit()
    except IntegrityError as e:                                  # the same name saved by someone else in between
        await session.rollback()
        raise PartConflict("There is already a part with that name") from e
    return part


async def remove(session: AsyncSession, part: Part) -> None:
    """Delete a part. Its files stay, and so does what projects hold. `PartConflict` while an assembly uses it."""
    async with write_lock:                                       # not while its files or components are being written
        used = (await used_in(session, [part.id])).get(part.id, [])
        if used:
            raise PartConflict(f"“{part.name}” is used in {', '.join(f'“{a.name}”' for a in used)}. Take it out there first")
        for table in (ProjectItem, ProjectPart):
            await session.execute(update(table).where(table.library_part_id == part.id).values(library_part_id=None))
        await session.execute(delete(PartComponent).where(PartComponent.assembly_id == part.id))
        await session.execute(delete(Part).where(Part.id == part.id))
        await session.commit()


async def used_in(session: AsyncSession, part_ids: Sequence[int]) -> dict[int, list[Part]]:
    """{part id: the assemblies directly made with it}; a part used nowhere is absent."""
    out: dict[int, list[Part]] = {}
    for part_id, assembly in (await session.execute(
            select(PartComponent.part_id, Part).join(Part, Part.id == PartComponent.assembly_id)
            .where(PartComponent.part_id.in_(part_ids)).order_by(Part.name_key))).all():
        out.setdefault(part_id, []).append(assembly)
    return out


# ---------- files ----------

async def files_by_part(session: AsyncSession, part_ids: Sequence[int]) -> dict[int, list[tuple[UploadedFile, list[PartFile]]]]:
    """{part id: [(file, what of it)]}, in the order the files were linked; a part without files is absent."""
    rows = (await session.execute(
        select(PartFile, UploadedFile).join(UploadedFile, UploadedFile.id == PartFile.file_id)
        .where(PartFile.part_id.in_(part_ids)).order_by(PartFile.id))).all()
    grouped: dict[int, dict[int, tuple[UploadedFile, list[PartFile]]]] = {}
    for link, f in rows:
        grouped.setdefault(link.part_id, {}).setdefault(f.id, (f, []))[1].append(link)
    return {pid: [(f, in_file_order(links)) for f, links in files.values()] for pid, files in grouped.items()}


def whole_and_pieces(kinds: Iterable[str]) -> bool:
    """Do these targets of one file name both the whole of it and a plate or object in it?"""
    kinds = set(kinds)
    return "file" in kinds and len(kinds) > 1


def overlap(kinds: Iterable[str]) -> bool:
    """Could one part made of these targets of one file print a piece twice? The whole file holds its plates, a plate its objects."""
    return len(set(kinds)) > 1


async def drop_stale_defaults(session: AsyncSession) -> None:
    """A default that is no longer one of the part's files is no default. Call after any change to `part_files`, before the commit."""
    await session.flush()
    await session.execute(update(Part).where(
        Part.default_file_id.is_not(None),
        ~exists().where(PartFile.part_id == Part.id, PartFile.file_id == Part.default_file_id)).values(default_file_id=None))


async def _kind_now(session: AsyncSession, part: Part) -> str:
    """The kind as saved, not as loaded before waiting for the lock."""
    kind = await session.scalar(select(Part.kind).where(Part.id == part.id))
    if kind is None:
        raise PartConflict(f"“{part.name}” was just deleted")
    return kind


async def set_files(session: AsyncSession, part: Part, links: Sequence[FileLinkIn]) -> None:
    """Replace the files that make a printed part. Raises `PartError` for a missing file or target, `PartConflict` when a target
    already makes another part or the part isn't printed."""
    resolver = TargetResolver()
    wanted: dict[tuple[FileId, str, str], str | None] = {}
    files: dict[FileId, UploadedFile] = {}
    for link in links:
        f = await session.get(UploadedFile, link.file_id)
        if f is None or await session.scalar(select(exists().where(UploadedFile.id == link.file_id, ~UploadedFile.in_library()))):
            raise PartError(f"File {link.file_id} is not in the library")
        try:
            ref, label = await resolver.resolve(f, link.kind, link.ref)
        except TargetError as e:
            raise PartError(str(e)) from e
        wanted[(f.id, link.kind, ref)] = label
        files[f.id] = f
    for f in files.values():                                     # both would print the pieces twice
        if overlap(kind for fid, kind, _ in wanted if fid == f.id):
            raise PartError(f"Choose the whole of {f.original_filename}, plates of it or objects in it, not a mix")
    async with write_lock:
        if links and await _kind_now(session, part) != PRINTED:
            raise PartConflict(f"“{part.name}” isn't a printed part, so it has no files")
        for (fid, kind, ref), label in wanted.items():
            for link, other in (await session.execute(select(PartFile, Part.name).join(Part, Part.id == PartFile.part_id).where(
                    PartFile.file_id == fid, Part.id != part.id).order_by(PartFile.id))).all():
                if (link.target_kind, link.target_ref) == (kind, ref) or whole_and_pieces([link.target_kind, kind]):
                    of = f"{link.target_label} of " if link.target_label else ""
                    raise PartConflict(f"{of}{files[fid].original_filename} is already the part “{other}”")
        await _write_files(session, part, wanted)


async def _write_files(session: AsyncSession, part: Part, wanted: Mapping[tuple[FileId, str, str], str | None]) -> None:
    now = now_iso()
    kept = set()
    for row in (await session.execute(select(PartFile).where(PartFile.part_id == part.id))).scalars():
        key = (row.file_id, row.target_kind, row.target_ref)
        if key in wanted:
            kept.add(key)
            row.target_label = wanted[key]
        else:
            await session.delete(row)
    session.add_all([PartFile(part_id=part.id, file_id=f, target_kind=k, target_ref=r, target_label=label, created_at=now)
                     for (f, k, r), label in wanted.items() if (f, k, r) not in kept])
    part.updated_at = now
    try:
        await drop_stale_defaults(session)
        await session.commit()
    except IntegrityError as e:                                  # linked to another part, or deleted, in between
        await session.rollback()
        raise PartConflict("One of these files was just changed by someone else. Reload and try again") from e


# ---------- assemblies ----------

Edges = Mapping[int, Sequence[tuple[int, int]]]


async def _edges(session: AsyncSession) -> dict[int, list[tuple[int, int]]]:
    """{assembly id: [(part id, quantity)]} for the whole library, in order."""
    out: dict[int, list[tuple[int, int]]] = {}
    for a, p, q in (await session.execute(select(PartComponent.assembly_id, PartComponent.part_id, PartComponent.quantity)
                                          .order_by(PartComponent.sort_order, PartComponent.id))).all():
        out.setdefault(a, []).append((p, q))
    return out


def reaches(edges: Edges, start: int, target: int) -> bool:
    seen, todo = set(), [start]
    while todo:
        n = todo.pop()
        if n == target:
            return True
        if n not in seen:
            seen.add(n)
            todo.extend(p for p, _ in edges.get(n, ()))
    return False


def totals(edges: Edges, root: int) -> dict[int, int]:
    """{part id: how many go into one `root`} for everything below it, in the order a reader meets them: for each part the sum,
    over every route to it, of the product of the quantities on the route. A route back to a part it came through is ignored, so
    a loop in the data (no save makes one) ends too."""
    met: list[int] = []                                          # first-met order, for display
    done: list[int] = []                                         # children before parents
    kept: dict[int, list[tuple[int, int]]] = {}                  # the edges that don't loop
    on_route, stack = {root}, [(root, iter(edges.get(root, ())))]
    kept[root] = []
    while stack:
        node, children = stack[-1]
        for child, qty in children:
            if child in on_route:
                continue
            kept[node].append((child, qty))
            if child not in kept:
                kept[child] = []
                met.append(child)
                on_route.add(child)
                stack.append((child, iter(edges.get(child, ()))))
                break
        else:
            stack.pop()
            on_route.discard(node)
            done.append(node)
    count = {root: 1}
    for node in reversed(done):                                  # every parent is counted before its children
        for child, qty in kept[node]:
            count[child] = count.get(child, 0) + count[node] * qty
    return {n: count[n] for n in met}


async def components_of(session: AsyncSession, assembly_ids: Sequence[int]) -> dict[int, list[tuple[Part, int]]]:
    out: dict[int, list[tuple[Part, int]]] = {}
    for c, p in (await session.execute(
            select(PartComponent, Part).join(Part, Part.id == PartComponent.part_id)
            .where(PartComponent.assembly_id.in_(assembly_ids)).order_by(PartComponent.sort_order, PartComponent.id))).all():
        out.setdefault(c.assembly_id, []).append((p, c.quantity))
    return out


async def set_components(session: AsyncSession, part: Part, components: Sequence[tuple[PartId, int]]) -> None:
    """Replace what an assembly is made of. Raises `PartError` for an unknown part, one listed twice or a quantity below 1, and
    `PartConflict` when the part isn't an assembly or would end up inside itself."""
    ids = [pid for pid, _ in components]
    if len(set(ids)) != len(ids):
        raise PartError("A part is listed twice: set its quantity instead")
    if any(q < 1 for _, q in components):
        raise PartError("A quantity must be at least 1")
    async with write_lock:
        if components and await _kind_now(session, part) != ASSEMBLY:
            raise PartConflict(f"“{part.name}” isn't an assembly, so it isn't made of other parts")
        names = {p.id: p.name for p in (await session.execute(select(Part).where(Part.id.in_(ids)))).scalars()}
        edges = await _edges(session)
        for pid in ids:
            if pid not in names:
                raise PartError(f"Part {pid} is not in the library")
            if pid == part.id:
                raise PartConflict(f"“{part.name}” can't be part of itself")
            if reaches(edges, pid, part.id):
                raise PartConflict(f"“{names[pid]}” already contains “{part.name}”, so it can't go inside it")
        await session.execute(delete(PartComponent).where(PartComponent.assembly_id == part.id))
        session.add_all([PartComponent(assembly_id=part.id, part_id=pid, quantity=q, sort_order=n)
                         for n, (pid, q) in enumerate(components)])
        part.updated_at = now_iso()
        try:
            await session.commit()
        except IntegrityError as e:                              # one of them was deleted in between
            await session.rollback()
            raise PartConflict("One of these parts was just changed by someone else. Reload and try again") from e


# ---------- what choosing a part means ----------

@dataclass(frozen=True)
class Source:
    """One project item: `kind` / `ref` as `ProjectItem.kind` / `source_ref`."""
    kind: str
    ref: str | None
    label: str | None


@dataclass(frozen=True)
class FileChoice:
    file: UploadedFile
    sources: list[Source]
    usable: bool


@dataclass(frozen=True)
class Line:
    part: Part
    quantity: int
    choices: list[FileChoice] = field(default_factory=list)
    file_id: FileId | None = None                                # the file used without asking


def sources_of(f: UploadedFile, links: Sequence[PartFile]) -> list[Source]:
    """The project items that print these targets. A whole 3MF is each of its plates."""
    kind = file_kind(f.original_filename)
    if kind == "stl":
        return [Source("stl", None, None)]
    plate_kind = "3mf_plate" if kind == "3mf" else "gcode"
    out: dict[tuple[str, str | None], Source] = {}
    for link in links:
        if link.target_kind == "file":
            numbers = [str(p["plate_number"]) for p in (f.plates or []) if p.get("plate_number") is not None] or ["1"]
            found = [Source(plate_kind, n, f"Plate {n}" if len(numbers) > 1 else None) for n in numbers]
        else:
            found = [Source("3mf_object" if link.target_kind == "3mf_object" else plate_kind, link.target_ref, link.target_label)]
        for s in found:
            out.setdefault((s.kind, s.ref), s)
    return list(out.values())


def usable(f: UploadedFile) -> bool:
    return not f.missing and not f.damaged and Path(f.original_filename).suffix.lower() in MODEL_EXTS


def pick_file(default_file_id: FileId | None, choices: Sequence[FileChoice]) -> FileId | None:
    """The default, else the only file linked; None means a person has to choose (or there is nothing to print). A file that is
    away is never replaced by another one without asking: the other may be an old version."""
    able = [c.file.id for c in choices if c.usable]
    if default_file_id in able:
        return default_file_id
    return able[0] if able and len(choices) == 1 else None


async def contents(session: AsyncSession, part: Part) -> list[Line]:
    """The printed and purchased parts in one `part` (itself, unless it is an assembly), each once with its total."""
    counts = totals(await _edges(session), part.id) if part.kind == ASSEMBLY else {part.id: 1}
    parts = {p.id: p for p in (await session.execute(select(Part).where(Part.id.in_(counts)))).scalars()}
    files = await files_by_part(session, list(counts))
    lines = []
    for pid, quantity in counts.items():
        p = parts.get(PartId(pid))
        if p is None or p.kind == ASSEMBLY:
            continue
        choices = [FileChoice(f, sources_of(f, links), usable(f)) for f, links in files.get(pid, [])]
        lines.append(Line(p, quantity, choices, pick_file(p.default_file_id, choices)))
    return lines
