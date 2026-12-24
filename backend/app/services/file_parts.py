"""The part names a person gives a library file: what it makes, in their words rather than the file's name.

A name sits on the whole file, or on plates / objects of a 3MF that holds several parts. The same name on several of them is
one part (a model that was split into STLs and merged into one 3MF). Names are matched without regard to case or spacing, and
a name already used elsewhere keeps the spelling it has there, so typing "bracket" doesn't start a second "Bracket"."""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import FileId
from ..models import FilePart, UploadedFile
from .file_targets import TargetError, TargetResolver


@dataclass(frozen=True)
class PartName:
    name: str
    kind: str = "file"
    ref: str | None = None


def clean_name(name: str) -> str:
    return " ".join(name.split())


async def known_names(session: AsyncSession) -> list[str]:
    """Every part name in use, once, A to Z (for picking an existing one)."""
    names = (await session.execute(select(FilePart.name).order_by(FilePart.id))).scalars()
    return sorted({n.casefold(): n for n in reversed(list(names))}.values(), key=str.casefold)


def _in_file_order(rows: Iterable[FilePart]) -> list[FilePart]:
    """The whole file first, then plates by number, then objects."""
    order = {"file": 0, "3mf_plate": 1, "3mf_object": 2}
    return sorted(rows, key=lambda r: (order.get(r.target_kind, 9), int(r.target_ref) if r.target_ref.isdigit() else 0, r.target_ref))


async def parts_of(session: AsyncSession, file_id: FileId) -> list[FilePart]:
    return _in_file_order((await session.execute(select(FilePart).where(FilePart.file_id == file_id))).scalars())


async def names_by_file(session: AsyncSession, file_ids: Sequence[int]) -> dict[int, list[str]]:
    """{file id: its part names, each once}; a file without any is absent."""
    if not file_ids:
        return {}
    rows = (await session.execute(select(FilePart).where(FilePart.file_id.in_(file_ids)))).scalars()
    out: dict[int, list[str]] = {}
    for r in _in_file_order(rows):
        names = out.setdefault(r.file_id, [])
        if r.name not in names:
            names.append(r.name)
    return out


async def set_parts(session: AsyncSession, file: UploadedFile, parts: Sequence[PartName]) -> None:
    """Replace the file's part names. Raises `TargetError` for a target the file doesn't have, a blank name, or one target
    named twice."""
    resolver = TargetResolver()
    elsewhere = (await session.execute(select(FilePart.name).where(FilePart.file_id != file.id).order_by(FilePart.id))).scalars()
    spelling = {n.casefold(): n for n in reversed(list(elsewhere))}
    rows: dict[tuple[str, str], tuple[str, str | None]] = {}
    for p in parts:
        name = clean_name(p.name)
        if not name:
            raise TargetError("A part needs a name")
        ref, label = await resolver.resolve(file, p.kind, p.ref)
        if (p.kind, ref) in rows:
            raise TargetError(f"{label or 'The file'} is named twice")
        rows[(p.kind, ref)] = (spelling.setdefault(name.casefold(), name), label)
    await session.execute(delete(FilePart).where(FilePart.file_id == file.id))
    now = datetime.now(timezone.utc).isoformat()
    session.add_all([FilePart(file_id=file.id, target_kind=k, target_ref=r, target_label=label, name=name, created_at=now)
                     for (k, r), (name, label) in rows.items()])
    await session.commit()
