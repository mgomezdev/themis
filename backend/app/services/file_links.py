"""Links from a pre-sliced library file to the model files it prints (BIZ-392).

A person links a .gcode / .gcode.3mf (say one added from a printer's history) to the library models on its plate, so the
file shows what it makes and its completed jobs count as prints of those models. Suggestions come from the file itself:
the object labels the format provider reads off its plates, and its own name, matched against library model names.
Labels stay opaque: matching is a generic word-prefix test, nothing slicer-specific."""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..ids import FileId
from ..models import FileLink, Job, UploadedFile
from .library_scanner import is_presliced_name, presliced_suffix
from .library_store import get_library_store, with_local_path
from .providers.slicing import get_format_provider

_WORD = re.compile(r"[a-z0-9]+")
_MODEL_EXT = re.compile(r"\.(stl|3mf|step|stp|obj)$", re.I)


class LinkError(ValueError):
    """The link set can't be saved (the message says why)."""


def _words(name: str) -> list[str]:
    return _WORD.findall(_MODEL_EXT.sub("", name.strip()).lower())


def _stem_matches(model_name: str, text: str) -> bool:
    """`text` (an object label or the G-code's own name) starts with the model's name, word for word."""
    model, words = _words(model_name), _words(text)
    return bool(model) and words[:len(model)] == model


async def _completed(session: AsyncSession, file_ids: list[FileId]) -> dict[int, int]:
    if not file_ids:
        return {}
    rows = await session.execute(select(Job.uploaded_file_id, func.count()).where(
        Job.uploaded_file_id.in_(file_ids), Job.status == JobStatus.COMPLETE).group_by(Job.uploaded_file_id))
    return {fid: n for fid, n in rows.all()}


async def links_of(session: AsyncSession, file: UploadedFile) -> dict[str, Any]:
    """A pre-sliced file: the models it `prints` and its own completed jobs. A model file: the pre-sliced files `printed_by`
    it with each one's completed jobs, and `completed_jobs` = its own plus theirs (what print tracking counts for it).
    A link is per file, not per plate: every completed job of a linked multi-plate file counts, whichever plate it ran."""
    if is_presliced_name(file.original_filename):
        rows = (await session.execute(select(UploadedFile.id, UploadedFile.original_filename)
                                      .join(FileLink, FileLink.model_file_id == UploadedFile.id)
                                      .where(FileLink.sliced_file_id == file.id).order_by(UploadedFile.original_filename))).all()
        done = await _completed(session, [file.id])
        return {"prints": [{"file_id": i, "filename": n, "completed_jobs": 0} for i, n in rows], "printed_by": [],
                "completed_jobs": done.get(file.id, 0)}
    rows = (await session.execute(select(UploadedFile.id, UploadedFile.original_filename)
                                  .join(FileLink, FileLink.sliced_file_id == UploadedFile.id)
                                  .where(FileLink.model_file_id == file.id).order_by(UploadedFile.original_filename))).all()
    done = await _completed(session, [file.id, *(i for i, _ in rows)])
    by = [{"file_id": i, "filename": n, "completed_jobs": done.get(i, 0)} for i, n in rows]
    return {"prints": [], "printed_by": by, "completed_jobs": done.get(file.id, 0) + sum(b["completed_jobs"] for b in by)}


async def set_links(session: AsyncSession, file: UploadedFile, model_file_ids: list[int]) -> None:
    """Replace the models a pre-sliced file prints. Each must be a library model file (not pre-sliced, not the file itself)."""
    if not is_presliced_name(file.original_filename):
        raise LinkError("Only a pre-sliced file (.gcode / .gcode.3mf) links to the models it prints")
    wanted = set(model_file_ids)
    found = {i: n for i, n in (await session.execute(select(UploadedFile.id, UploadedFile.original_filename)
                                                     .where(UploadedFile.id.in_(wanted)))).all()} if wanted else {}
    missing = sorted(wanted - found.keys())
    if missing:
        raise LinkError(f"No library file {missing[0]}")
    sliced = sorted(i for i, n in found.items() if is_presliced_name(n))
    if sliced:
        raise LinkError(f"File {sliced[0]} is pre-sliced, not a model")
    await session.execute(delete(FileLink).where(FileLink.sliced_file_id == file.id))
    now = datetime.now(timezone.utc).isoformat()
    session.add_all([FileLink(sliced_file_id=file.id, model_file_id=FileId(i), created_at=now) for i in sorted(wanted)])
    await session.commit()


def _labels(relative_path: str, plates: int) -> list[str]:
    """Every object label on the file's plates (blocking: reads the artifact)."""
    provider = get_format_provider()

    def read(path: str) -> list[str]:
        out: list[str] = []
        for n in range(1, max(plates, 1) + 1):
            objs = provider.parse_plate_objects(path, n)
            out += [o.label for o in (objs.objects if objs else ())]
        return out
    return with_local_path(get_library_store(), relative_path, read, [])


async def suggestions(session: AsyncSession, file: UploadedFile) -> list[dict[str, Any]]:
    """Library models this pre-sliced file seems to print and isn't linked to yet: a plate object label (`reason: object`)
    or the file's own name (`reason: filename`) starts with the model's name. Longest name first, so `Benchy Hull` beats
    `Benchy`; empty for a model file."""
    if not is_presliced_name(file.original_filename):
        return []
    labels = await asyncio.to_thread(_labels, file.relative_path, len(file.plates or []))
    linked = set((await session.execute(select(FileLink.model_file_id).where(FileLink.sliced_file_id == file.id))).scalars())
    models = [(i, n) for i, n in (await session.execute(select(UploadedFile.id, UploadedFile.original_filename)
                                                        .where(UploadedFile.missing.is_(False)))).all()
              if i not in linked and i != file.id and not is_presliced_name(n)]
    own = file.original_filename[:-len(presliced_suffix(file.original_filename))]
    out: list[dict[str, Any]] = []
    for i, n in sorted(models, key=lambda m: (-len(_words(m[1])), m[1])):
        if any(_stem_matches(n, lb) for lb in labels):
            out.append({"file_id": i, "filename": n, "reason": "object"})
        elif _stem_matches(n, own):
            out.append({"file_id": i, "filename": n, "reason": "filename"})
    return out
