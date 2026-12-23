"""The file side of the part library: which parts a file makes (`/files/{id}/parts`), named by a person.

A name is a part (`services/part_library.py`): naming a file after a part that exists links it, a new name starts a printed part.
A name sits on the whole file, or on plates / objects of a 3MF that holds several parts; the same name on several of them is one
part (a model that was split into STLs and merged into one 3MF). Taking a name off a file leaves the part in the library."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import FileId
from ..models import Part, PartFile, UploadedFile
from . import part_library
from .file_targets import TargetError, TargetResolver


@dataclass(frozen=True)
class PartName:
    name: str
    kind: str = "file"
    ref: str | None = None


async def known_names(session: AsyncSession) -> list[str]:
    """The names a file can be given: every printed part, A to Z."""
    return list((await session.execute(
        select(Part.name).where(Part.kind == part_library.PRINTED).order_by(Part.name_key))).scalars())


async def parts_of(session: AsyncSession, file_id: FileId) -> list[tuple[PartFile, Part]]:
    rows = (await session.execute(select(PartFile, Part).join(Part, Part.id == PartFile.part_id)
                                  .where(PartFile.file_id == file_id))).all()
    parts = {link.id: part for link, part in rows}
    return [(link, parts[link.id]) for link in part_library.in_file_order(link for link, _ in rows)]


async def names_by_file(session: AsyncSession, file_ids: Sequence[int]) -> dict[int, list[str]]:
    """{file id: its part names, each once}; a file without any is absent."""
    if not file_ids:
        return {}
    rows = (await session.execute(select(PartFile, Part.name).join(Part, Part.id == PartFile.part_id)
                                  .where(PartFile.file_id.in_(file_ids)))).all()
    names = {link.id: name for link, name in rows}
    out: dict[int, list[str]] = {}
    for link in part_library.in_file_order(link for link, _ in rows):
        found = out.setdefault(link.file_id, [])
        if names[link.id] not in found:
            found.append(names[link.id])
    return out


async def set_parts(session: AsyncSession, file: UploadedFile, parts: Sequence[PartName]) -> None:
    """Replace the parts the file makes. Raises `TargetError` for a target the file doesn't have, a blank name, one target named
    twice, or the name of a part that isn't printed."""
    resolver = TargetResolver()
    wanted: dict[tuple[str, str], tuple[str, str | None]] = {}
    for p in parts:
        name = part_library.clean_name(p.name)
        if not name:
            raise TargetError("A part needs a name")
        ref, label = await resolver.resolve(file, p.kind, p.ref)
        if (p.kind, ref) in wanted:
            raise TargetError(f"{label or 'The file'} is named twice")
        wanted[(p.kind, ref)] = (name, label)
    if part_library.whole_and_pieces(kind for kind, _ in wanted):
        raise TargetError(f"Name the whole of {file.original_filename} or pieces of it, not both")
    by_name: dict[str, set[str]] = {}
    for (kind, _), (name, _) in wanted.items():
        by_name.setdefault(part_library.name_key(name), set()).add(kind)
        if part_library.overlap(by_name[part_library.name_key(name)]):
            raise TargetError(f"“{name}” is a plate and an object of {file.original_filename}: choose plates or objects, or it could print twice")
    async with part_library.write_lock:
        await _write(session, file, wanted)


async def _write(session: AsyncSession, file: UploadedFile, wanted: Mapping[tuple[str, str], tuple[str, str | None]]) -> None:
    now = part_library.now_iso()
    found: dict[str, Part] = {}
    for name, _ in wanted.values():
        key = part_library.name_key(name)
        if key in found:
            continue
        part = await part_library.by_name(session, name)
        if part is None:
            part = Part(name=name, name_key=key, kind=part_library.PRINTED, created_at=now, updated_at=now)
            session.add(part)
        elif part.kind != part_library.PRINTED:
            raise TargetError(f"“{part.name}” is {'an assembly' if part.kind == part_library.ASSEMBLY else 'a purchased part'} "
                              "in the part library. Only printed parts have files")
        found[key] = part
    await session.flush()
    await session.execute(delete(PartFile).where(PartFile.file_id == file.id))
    session.add_all([PartFile(part_id=found[part_library.name_key(name)].id, file_id=file.id, target_kind=k, target_ref=r,
                              target_label=label, created_at=now) for (k, r), (name, label) in wanted.items()])
    await part_library.drop_stale_defaults(session)
    await session.commit()
