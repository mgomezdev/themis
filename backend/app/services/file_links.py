"""Links from a pre-sliced library file to the model files it prints (BIZ-392).

A person links a .gcode / .gcode.3mf (say one added from a printer's history) to the library models on its plate, so the
file shows what it makes and its completed jobs count as prints of those models. Suggestions come from the file itself:
the object labels the format provider reads off its plates, and its own name, matched against library model names.
Labels stay opaque: matching is a generic word-prefix test, nothing slicer-specific."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..ids import FileId
from ..models import FileLink, Job, UploadedFile
from .file_targets import TargetError as LinkError, TargetResolver, is_3mf_model
from .library_scanner import is_presliced_name, presliced_suffix
from .library_store import get_library_store, with_local_path
from .providers.slicing import get_format_provider

_WORD = re.compile(r"[a-z0-9]+")
_MODEL_EXT = re.compile(r"\.(stl|3mf|step|stp|obj)$", re.I)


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


@dataclass(frozen=True)
class LinkTarget:
    """One link to make: a model file and, for a 3MF, which plate or object of it (BIZ-392: "the link to parts")."""
    model_file_id: int
    kind: str = "file"
    ref: str | None = None


def _entry(file_id: int, filename: str, removed: bool, kind: str, ref: str, label: str | None, completed: int) -> dict[str, Any]:
    return {"file_id": file_id, "filename": filename, "removed": removed, "target_kind": kind, "target_ref": ref or None,
            "target_label": label, "completed_jobs": completed}


async def links_of(session: AsyncSession, file: UploadedFile) -> dict[str, Any]:
    """A pre-sliced file: the model parts it `prints` and its own completed jobs. A model file: the pre-sliced files
    `printed_by` it (one entry per linked part) with each one's completed jobs, and `completed_jobs` = its own plus each
    linked file's once, however many of its parts that file links. Every completed job of a linked file counts."""
    if is_presliced_name(file.original_filename):
        rows = (await session.execute(
            select(UploadedFile.id, UploadedFile.original_filename, UploadedFile.removed, FileLink.target_kind, FileLink.target_ref,
                   FileLink.target_label)
            .join(FileLink, FileLink.model_file_id == UploadedFile.id).where(FileLink.sliced_file_id == file.id)
            .order_by(UploadedFile.original_filename, FileLink.target_kind, FileLink.target_ref))).all()
        done = await _completed(session, [file.id])
        return {"prints": [_entry(i, n, gone, k, r, lb, 0) for i, n, gone, k, r, lb in rows], "printed_by": [],
                "completed_jobs": done.get(file.id, 0)}
    rows = (await session.execute(
        select(UploadedFile.id, UploadedFile.original_filename, UploadedFile.removed, FileLink.target_kind, FileLink.target_ref, FileLink.target_label)
        .join(FileLink, FileLink.sliced_file_id == UploadedFile.id).where(FileLink.model_file_id == file.id)
        .order_by(UploadedFile.original_filename, FileLink.target_kind, FileLink.target_ref))).all()
    linked = sorted({i for i, *_ in rows})
    done = await _completed(session, [file.id, *linked])
    by = [_entry(i, n, gone, k, r, lb, done.get(i, 0)) for i, n, gone, k, r, lb in rows]
    return {"prints": [], "printed_by": by, "completed_jobs": done.get(file.id, 0) + sum(done.get(i, 0) for i in linked)}


async def set_links(session: AsyncSession, file: UploadedFile, targets: list[LinkTarget]) -> None:
    """Replace what a pre-sliced file prints. Each target is a library model file (not pre-sliced, not the file itself): an
    STL links whole (`file`); a 3MF names a plate it has (`3mf_plate`) or one of its objects (`3mf_object`). A whole-file
    link to a 3MF made before parts were required is kept while it is sent back unchanged."""
    if not is_presliced_name(file.original_filename):
        raise LinkError("Only a pre-sliced file (.gcode / .gcode.3mf) links to the models it prints")
    wanted = {t.model_file_id for t in targets}
    found: dict[int, UploadedFile] = {r.id: r for r in (await session.execute(select(UploadedFile).where(UploadedFile.id.in_(wanted)))).scalars()} \
        if wanted else {}
    missing = sorted(wanted - found.keys())
    if missing:
        raise LinkError(f"No library file {missing[0]}")
    sliced = sorted(i for i, f in found.items() if is_presliced_name(f.original_filename))
    if sliced:
        raise LinkError(f"File {sliced[0]} is pre-sliced, not a model")
    legacy = set((await session.execute(select(FileLink.model_file_id).where(
        FileLink.sliced_file_id == file.id, FileLink.target_kind == "file"))).scalars())
    resolver = TargetResolver()
    rows: dict[tuple[int, str, str], str | None] = {}
    for t in targets:
        model, kind = found[t.model_file_id], t.kind or "file"
        if kind == "file" and is_3mf_model(model.original_filename) and model.id not in legacy:
            raise LinkError(f"Choose the plate or object of {model.original_filename} that this file prints")
        ref, label = await resolver.resolve(model, kind, t.ref)
        rows[(model.id, kind, ref)] = label
    await session.execute(delete(FileLink).where(FileLink.sliced_file_id == file.id))
    now = datetime.now(timezone.utc).isoformat()
    session.add_all([FileLink(sliced_file_id=file.id, model_file_id=FileId(i), target_kind=k, target_ref=r, target_label=lb,
                              created_at=now) for (i, k, r), lb in sorted(rows.items())])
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
    `Benchy`; empty for a model file. `needs_part`: a 3MF, so linking it names a plate or object."""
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
            out.append({"file_id": i, "filename": n, "reason": "object", "needs_part": is_3mf_model(n)})
        elif _stem_matches(n, own):
            out.append({"file_id": i, "filename": n, "reason": "filename", "needs_part": is_3mf_model(n)})
    return out
