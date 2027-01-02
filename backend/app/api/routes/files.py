from __future__ import annotations
import asyncio
import dataclasses
import contextlib
import hashlib
import io
import os
import logging
from datetime import datetime, timezone
import mimetypes
import uuid
from pathlib import Path
from typing import AsyncIterator, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile, Query
from fastapi.responses import StreamingResponse
from starlette.concurrency import iterate_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ... import config
from ...auth import require_scope
from ...database import get_session
from ...enums import JobStatus
from ...models import FileMachineEligibility, UploadedFile, Part, PartFile, Tag, FileTag, Job, Printer, ProjectItem, SlicedVersion
from ...services.library_scanner import (
    LibraryScanner, file_kind, folder_of, fresh_content_hash, is_presliced_name, is_taken, paths_there, ACTIVE_JOB_STATUSES,
    MODEL_EXTS,
)
from ...services import file_links, file_parts, file_targets, gcode_eligibility, lost_files, model_targets, part_library, slice_cache, slicer_profiles
from ...services.artifact_store import (
    ArtifactError, ArtifactExists, ArtifactNotFound, ArtifactStore, InvalidArtifactKey, PART_SUFFIX, validate_key,
)
from ...services.library_store import (
    HISTORY_PREFIX, is_history_key,
    folder_key, get_filecache_store, get_library_store, is_reserved_name, join_key, key_name, move_unique, unique_key, with_local_path,
)
from ...services.print_artifacts import sliced_kind
from ...services.queue_engine import queue_engine
from ...services.providers.slicing import slicing_provider_for
from ...ids import FileId, TagId
from ..schemas.jobs import SettingTranslationOut
from ..schemas.files import (
    DuplicateFilesOut, EmbeddedSettingOut, FileDeletedOut, FileEligibilityOut, FileLinkSuggestionOut, FileLinksOut, FilePartOut, FilePlatesOut, FileTagLinkOut, FolderDeletedOut, FolderNodeOut,
    FolderPathOut, LibraryFileOut, LostFileOut, ModelFilamentOut, ModelObjectOut, RescanOut, SlicedVersionOut,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/files", tags=["files"])


# ---------- helpers ----------

def _safe_subpath(root: Path, relative: str) -> Path:
    """Resolve `relative` under `root`, rejecting traversal outside it."""
    target = (root / relative.strip("/\\")).resolve()
    root_resolved = root.resolve()
    if target != root_resolved and root_resolved not in target.parents:
        raise HTTPException(400, "Path escapes the library root")
    # BIZ-441: `job-history:` is the reserved key prefix of job history files, and the history folder itself (when the
    # library holds the data dir) belongs to Themis: neither is ever a library folder.
    first = target.relative_to(root_resolved).as_posix().split("/", 1)[0].lower()   # resolved: `./`, `a/../` can't hide it
    history = config.get_job_history_dir().resolve()
    if first == HISTORY_PREFIX.rstrip("/") or target == history or history in target.parents:
        raise HTTPException(400, "That folder is reserved for the job history")
    return target


def _content_disposition(filename: str) -> str:
    """Same header Starlette's FileResponse(filename=...) builds."""
    try:
        filename.encode("ascii")
        return f'attachment; filename="{filename}"'
    except UnicodeEncodeError:
        return f"attachment; filename*=utf-8''{quote(filename)}"


async def _artifact_response(store: ArtifactStore, key: str, media_type: str, filename: str | None = None) -> StreamingResponse:
    """Stream a stored artifact without a local path (a remote store has none). `ArtifactNotFound` -> 404 by the caller."""
    fh = await asyncio.to_thread(store.open, key)
    try:
        size = os.fstat(fh.fileno()).st_size   # the opened inode, so a concurrent overwrite cannot desync the length
    except (AttributeError, OSError, io.UnsupportedOperation):   # non-file handle (remote backend)
        size = (await asyncio.to_thread(store.stat, key)).size

    async def body() -> AsyncIterator[bytes]:
        try:
            async for chunk in iterate_in_threadpool(iter(lambda: fh.read(1024 * 1024), b"")):
                yield chunk
        finally:
            fh.close()

    headers = {"content-length": str(size)}
    if filename is not None:
        headers["content-disposition"] = _content_disposition(filename)
    return StreamingResponse(body(), media_type=media_type, headers=headers)


async def _tags_for(session: AsyncSession, file_ids: list[int]) -> dict[int, list[dict]]:
    if not file_ids:
        return {}
    rows = (await session.execute(
        select(FileTag.file_id, Tag).join(Tag, Tag.id == FileTag.tag_id)
        .where(FileTag.file_id.in_(file_ids))
    )).all()
    out: dict[int, list[dict]] = {}
    for file_id, tag in rows:
        out.setdefault(file_id, []).append(
            {"id": tag.id, "name": tag.name, "color": tag.color, "category": tag.category})
    return out


async def _cache_for(session: AsyncSession, file_ids: list[int]) -> dict:
    """Per-file facts from other tables, batched: `parts` = its part names; slicing cache: `counts` = how many cached versions each model has (versions
    whose file is present), `versions` = the version a cached file *is* (BIZ-193/196)."""
    if not file_ids:
        return {"counts": {}, "versions": {}, "eligibility": {}, "parts": {}}
    eligibility = await gcode_eligibility.eligibility_for_files(session, file_ids)
    counts = dict((await session.execute(
        select(SlicedVersion.source_file_id, func.count(SlicedVersion.id))
        .join(UploadedFile, UploadedFile.id == SlicedVersion.file_id)
        .where(SlicedVersion.source_file_id.in_(file_ids), UploadedFile.missing.is_(False))
        .group_by(SlicedVersion.source_file_id)
    )).all())
    versions = {v.file_id: v for v in (await session.execute(
        select(SlicedVersion).where(SlicedVersion.file_id.in_(file_ids))
    )).scalars().all()}
    source_ids = {v.source_file_id for v in versions.values() if v.source_file_id}
    sources = {f.id: f for f in (await session.execute(
        select(UploadedFile).where(UploadedFile.id.in_(source_ids)))).scalars().all()} if source_ids else {}
    return {"counts": counts, "versions": versions, "sources": sources, "eligibility": eligibility,
            "parts": await file_parts.names_by_file(session, file_ids)}


def _version_summary(v: SlicedVersion, source: UploadedFile | None) -> dict:
    return {
        "id": v.id, "source_file_id": v.source_file_id,
        "source_filename": source.original_filename if source else None, "plate_number": v.plate_number,
        "machine_preset": v.machine_preset, "process_preset": v.process_preset,
        "filament_presets": v.filament_presets, "filament_type": v.filament_type, "filament_color": v.filament_color,
    }


def _to_dict(f: UploadedFile, tags: list[dict], cache: dict | None = None) -> dict:
    version = (cache or {}).get("versions", {}).get(f.id)
    source = (cache or {}).get("sources", {}).get(version.source_file_id) if version else None
    thumb = _thumb_url(f)
    if thumb is None and source is not None:   # a cached gcode with no embedded preview shows its model's plate
        thumb = next((t["thumbnail_url"] for t in _plate_thumbnail_urls(source)
                      if t["plate_number"] == version.plate_number), None) or _thumb_url(source)
    return {
        "id": f.id,
        "original_filename": f.original_filename,
        "relative_path": f.relative_path,
        "folder": f.folder,
        "size_bytes": f.size_bytes,
        "plate_count": len(f.plates or []),
        "uploaded_at": f.uploaded_at,
        "missing": f.missing,
        "kind": file_kind(f.original_filename),
        # Slicing cache: how many cached versions this model has / the version this cached file is.
        "sliced_version_count": (cache or {}).get("counts", {}).get(f.id, 0),
        "sliced_version": _version_summary(version, source) if version else None,
        # Pre-sliced G-code only (BIZ-263): `known` False = legacy/unknown machine eligibility; `model_uuids` = the printer models
        # it may be sent to (core registry ids). Null for model files, which the slicer targets at the printer.
        "eligibility": ({"known": bool(f.eligibility_known), "model_uuids": (cache or {}).get("eligibility", {}).get(f.id, [])}
                        if is_presliced_name(f.original_filename) else None),
        "tags": tags,
        "part_names": (cache or {}).get("parts", {}).get(f.id, []),
        "thumbnail_url": thumb,
        "plate_thumbnails": _plate_thumbnail_urls(f),
    }


def _plate_thumbnail_urls(f: UploadedFile) -> list[dict]:
    return [
        {"plate_number": p["plate_number"],
         "thumbnail_url": f"/api/v1/files/{f.id}/thumbnails/{Path(p['thumbnail_path']).name}"}
        for p in (f.plates or []) if p.get("thumbnail_path")
    ]


def _thumb_url(f: UploadedFile) -> str | None:
    urls = _plate_thumbnail_urls(f)
    return urls[0]["thumbnail_url"] if urls else None


def _tree_insert(root: dict, folder: str, files: int) -> None:
    node, path = root, ""
    for part in (p for p in folder.split("/") if p):
        path += "/" + part
        node = node["children"].setdefault(part, {"name": part, "path": path, "count": 0, "others": 0, "children": {}})
        node["count"] += files


async def _count_files(session: AsyncSession, root: dict) -> None:
    """Lay the index's file counts over the tree: one row per folder, never the files themselves."""
    for folder, files in (await session.execute(
            select(UploadedFile.folder, func.count()).where(UploadedFile.in_library()).group_by(UploadedFile.folder))).all():
        root["count"] += files
        _tree_insert(root, folder, files)


# ---------- list / tree ----------

@router.get("", summary="List files", response_model=list[LibraryFileOut], dependencies=[Depends(require_scope("files:read"))])
async def list_files(
    folder: str | None = None,
    tags: list[str] | None = Query(None),  # must be Query(): a bare list[str] is read as a JSON *body* on GET and silently ignored
    search: str | None = None,
    sort: str = "updated",
    kind: Literal["all", "models", "sliced"] = Query("all"),
    eligible_model: str | None = Query(None, description="Only pre-sliced files eligible for this printer-model UUID"),
    include_unknown_eligibility: bool = Query(False, description="With eligible_model: also list pre-sliced files whose eligibility is unknown"),
    include_removed: bool = Query(False, description="Also files a person removed that finished jobs printed (to name them)"),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """All files in the library, lost ones (`missing`) too. Optional filters: `folder` (prefix match),
    `tags` (all supplied tags must be present), `search` (substring of the filename or a part name),
    `kind` (`models` = sliceable .3mf/.stl, `sliced` = pre-sliced .gcode/.gcode.3mf, `all` default).
    `sort` accepts `updated` (default), `name`, or `size`."""
    query = select(UploadedFile).where(~UploadedFile.in_history() if include_removed else UploadedFile.in_library())
    if folder:      # narrowed in SQL, so a folder's page never loads the whole library; the exact (case-sensitive) match is below
        query = query.where((UploadedFile.folder == folder) | UploadedFile.folder.startswith(folder.rstrip("/") + "/", autoescape=True))
    rows = list((await session.execute(query)).scalars().all())
    if kind != "all":
        want_sliced = kind == "sliced"
        rows = [r for r in rows if is_presliced_name(r.original_filename) == want_sliced]
    if eligible_model:
        by_file = await gcode_eligibility.eligibility_for_files(session, [r.id for r in rows])
        rows = [r for r in rows if is_presliced_name(r.original_filename)
                and ((r.eligibility_known and eligible_model in by_file.get(r.id, []))
                     or (include_unknown_eligibility and not r.eligibility_known))]
    if folder:
        rows = [r for r in rows if r.folder == folder or r.folder.startswith(folder.rstrip("/") + "/")]
    if search:
        s = search.lower()
        named = await file_parts.names_by_file(session, [r.id for r in rows])
        rows = [r for r in rows if s in (r.original_filename or "").lower() or any(s in n.lower() for n in named.get(r.id, []))]
    tag_map = await _tags_for(session, [r.id for r in rows])
    if tags:
        wanted = set(tags)
        rows = [r for r in rows if wanted.issubset({t["name"] for t in tag_map.get(r.id, [])})]
    if sort == "name":
        rows.sort(key=lambda r: (r.original_filename or "").lower())
    elif sort == "size":
        rows.sort(key=lambda r: r.size_bytes, reverse=True)
    else:
        rows.sort(key=lambda r: r.uploaded_at, reverse=True)
    cache = await _cache_for(session, [r.id for r in rows])
    return [_to_dict(r, tag_map.get(r.id, []), cache) for r in rows]


@router.get("/tree", summary="Folder tree (index-derived)", response_model=FolderNodeOut, dependencies=[Depends(require_scope("files:read"))])
async def folder_tree(session: AsyncSession = Depends(get_session)) -> dict:
    """Hierarchical folder tree derived from the file index. Each node has
    `name`, `path`, `count` (files in this folder and below), and `children`.
    Empty folders are not included — use `/dirs` for those."""
    root: dict = {"name": "All files", "path": "", "count": 0, "others": 0, "children": {}}
    await _count_files(session, root)
    return root


@router.get("/dirs", summary="Folder tree with empty dirs", response_model=FolderNodeOut, dependencies=[Depends(require_scope("files:read"))])
async def folder_dirs(session: AsyncSession = Depends(get_session)) -> dict:
    """Folder hierarchy from the actual on-disk library directory — includes
    EMPTY folders (unlike /tree, which is index-derived) — with recursive file
    counts overlaid from the index, and in `others` how many files right in it the library doesn't list."""
    library = config.get_library_dir()
    root: dict = {"name": "All files", "path": "", "count": 0, "others": 0, "children": {}}

    def _ensure(parts: list[str]) -> dict:
        node = root
        path = ""
        for part in parts:
            path += "/" + part
            node = node["children"].setdefault(
                part, {"name": part, "path": path, "count": 0, "others": 0, "children": {}})
        return node

    # 1) skeleton from real directories (so empty folders appear)
    def _walk() -> None:
        for p in sorted(library.rglob("*")):
            parts = p.relative_to(library).as_posix().split("/")
            if p.is_dir():
                _ensure(parts)
            elif p.suffix.lower() not in MODEL_EXTS and not p.name.endswith(PART_SUFFIX):
                _ensure(parts[:-1])["others"] += 1
    if library.exists():
        await asyncio.to_thread(_walk)

    # 2) overlay recursive file counts from the index
    await _count_files(session, root)
    return root


@router.get("/part-names", summary="Part names in use", response_model=list[str], dependencies=[Depends(require_scope("files:read"))])
async def list_part_names(session: AsyncSession = Depends(get_session)) -> list[str]:
    """Every part name given to a file, once each, A to Z: what to offer when naming another file's part."""
    return await file_parts.known_names(session)


# ---------- upload ----------

@router.post(
    "/upload",
    status_code=201,
    response_model=LibraryFileOut,
    summary="Upload a file",
    responses={
        422: {"description": "Unsupported file type (only .3mf, .stl and .gcode accepted)"},
    },
    dependencies=[Depends(require_scope("files:write"))],
)
async def upload_file(
    file: UploadFile,
    folder: str = Form("/Job Uploads"),
    session: AsyncSession = Depends(get_session),
    eligible_model_uuids: list[str] = Form([]),
) -> dict:
    """Upload a .3mf, .stl, .gcode or .gcode.3mf (sliced archive) file to the library. If identical content already exists
    in the target folder the existing record is returned (deduplication by SHA-256).
    Thumbnail generation is triggered in the background for (unsliced) .3mf files.
    A pre-sliced file may carry `eligible_model_uuids` (printer-model registry ids it may be sent to); without them its machine
    eligibility is unknown until set (BIZ-263)."""
    if not isinstance(eligible_model_uuids, list):    # other routes call this function directly: Form's default object is "none given"
        eligible_model_uuids = []
    fname = (file.filename or "")
    ext = Path(fname).suffix.lower()
    if ext not in MODEL_EXTS:
        raise HTTPException(422, "Only .3mf, .stl and .gcode files are accepted")

    library = config.get_library_dir()
    folder_abs = _safe_subpath(library, folder)
    folder_abs.mkdir(parents=True, exist_ok=True)
    rel_dir = folder_abs.relative_to(library).as_posix()
    # folder_of() prepends "/" and uses the parent — mirror that for the root case too
    target_folder = "/" if rel_dir == "." else "/" + rel_dir
    folder_k = "" if rel_dir == "." else rel_dir
    clean_name = Path(fname).name
    try:
        validate_key(join_key(folder_k, clean_name))
    except InvalidArtifactKey:
        raise HTTPException(400, "Invalid filename")

    # Stream into a scratch artifact in the target folder (hashed while streaming; multi-hundred-MB packed plates are
    # routine, never whole in memory). The content hash decides dedup, and the collision-free final name is claimed
    # with an exclusive move, so a short scratch name also sidesteps any name-length limit.
    store = get_library_store()
    scratch = join_key(folder_k, f".upload-{uuid.uuid4().hex}{PART_SUFFIX}")
    try:
        info = await asyncio.to_thread(store.put, scratch, file.file)
        incoming_hash = info.sha256 or ""

        # Dedup: return existing record if same content is already in this folder.
        for existing in (await session.execute(
            select(UploadedFile)
            .where(UploadedFile.content_hash == incoming_hash)
            .where(UploadedFile.folder == target_folder)
            .where(~UploadedFile.in_history())
            .order_by(UploadedFile.missing, UploadedFile.id)
        )).scalars().all():
            if not await _shares_path(session, existing) and not await asyncio.to_thread(store.exists, existing.relative_path):
                # Its file is gone from the disk: these are the same bytes, so put them back.
                with contextlib.suppress(ArtifactExists):   # lost a race: whose bytes those are is checked next
                    await asyncio.to_thread(store.move, scratch, existing.relative_path)
            if not await _owns_file(session, store, existing, check=True):
                continue                                     # something else took its place: keep the upload as a file of its own
            await session.commit()
            if eligible_model_uuids and is_presliced_name(existing.original_filename):
                await _apply_eligibility(session, existing, eligible_model_uuids)
                await session.commit()
            return _to_dict(existing, [], await _cache_for(session, [existing.id]))

        # Only the name the person gave may take up an entry whose file is gone (below), never a number added to it.
        taken = await _paths_in(session, folder_k) - {join_key(folder_k, clean_name)}
        placed = await asyncio.to_thread(move_unique, store, scratch, folder_k, clean_name, taken)
    finally:
        await asyncio.to_thread(store.delete, scratch, missing_ok=True)  # no-op once moved

    key = placed.key
    scanner = LibraryScanner(session, library, config.get_filecache_dir(),
                             library_store=store, filecache_store=get_filecache_store())
    parsed = await asyncio.to_thread(scanner.read_plates, key)      # the slow part, before the first write
    # The file that was here is gone, but a project, a job or a part name kept its row: this is its next version, exactly as a
    # rescan would see it. A second row for the same path would let one delete the other's file.
    record = (await session.execute(select(UploadedFile).where(UploadedFile.relative_path == key)
                                    .order_by(UploadedFile.missing, UploadedFile.id).limit(1))).scalar_one_or_none()
    # A lost file came back in another folder: its entry goes with it, also to where some other lost file was.
    returned = None
    if record is None or (record.missing and record.content_hash != incoming_hash):
        returned = await scanner.without_file(incoming_hash, clean_name)
        if record is not None and returned is not None and returned.removed:
            returned = None
    if returned is not None:
        record = returned
        scanner.place(record, key, placed.size, placed.mtime)
    elif record is None:
        record = UploadedFile(original_filename=key_name(key), relative_path=key, folder=folder_of(key), plates=[],
                              uploaded_at=datetime.now(timezone.utc).isoformat())
        session.add(record)
        await session.flush()
    else:                                                        # other G-code: which printers it is for has to be said again
        await session.execute(delete(FileMachineEligibility).where(FileMachineEligibility.file_id == record.id))
        record.eligibility_known = False
        await session.execute(update(Job).where(Job.uploaded_file_id == record.id, Job.status.in_(ACTIVE_JOB_STATUSES))
                              .values(eligibility_confirmed=False))
    await scanner.refresh(record, incoming_hash, placed.size, placed.mtime, parsed)
    if eligible_model_uuids and is_presliced_name(record.original_filename):
        try:
            await _apply_eligibility(session, record, eligible_model_uuids)
        except HTTPException:
            await asyncio.to_thread(store.delete, key, missing_ok=True)   # a rejected eligibility must not leave an unregistered upload behind
            await session.rollback()
            raise
    await session.commit()
    await session.refresh(record)
    return _to_dict(record, [], await _cache_for(session, [record.id]))


async def _apply_eligibility(session: AsyncSession, record: UploadedFile, model_uuids: list[str]) -> None:
    try:
        await gcode_eligibility.set_eligibility(session, record, model_uuids)
    except ValueError as e:
        raise HTTPException(422, str(e))


class EligibilityBody(BaseModel):
    model_uuids: list[str]


@router.get("/{file_id}/eligibility", summary="Machine eligibility of a pre-sliced G-code file", response_model=FileEligibilityOut,
            responses={404: {"description": "File not found"}}, dependencies=[Depends(require_scope("files:read"))])
async def get_eligibility(file_id: FileId, session: AsyncSession = Depends(get_session)) -> dict:
    """`{known, models: [{model_uuid, source, display_name, manufacturer_name}]}`. `known: false` = legacy/unknown: it is never
    treated as a confirmed match, and a job for it needs explicit confirmation."""
    record = await session.get(UploadedFile, file_id)
    if record is None:
        raise HTTPException(404, f"File {file_id} not found")
    return await gcode_eligibility.eligibility_of(session, file_id)


@router.put("/{file_id}/eligibility", summary="Set the printer models a pre-sliced G-code file may be sent to", response_model=FileEligibilityOut,
            responses={404: {"description": "File not found"}, 422: {"description": "Not a pre-sliced file, or an unknown model"}},
            dependencies=[Depends(require_scope("files:write"))])
async def put_eligibility(file_id: FileId, body: EligibilityBody, session: AsyncSession = Depends(get_session)) -> dict:
    """Replace the file's eligibility with exactly these registry models. Queued jobs are re-checked at their next queue pull."""
    record = await session.get(UploadedFile, file_id)
    if record is None:
        raise HTTPException(404, f"File {file_id} not found")
    await _apply_eligibility(session, record, body.model_uuids)
    await session.commit()
    queue_engine.wake()
    return await gcode_eligibility.eligibility_of(session, file_id)


class FileLinkTargetIn(BaseModel):
    model_file_id: int
    target_kind: Literal["file", "3mf_plate", "3mf_object"] = Field(
        "file", description="file for an STL; a 3MF names a plate (3mf_plate) or an object (3mf_object)")
    target_ref: str | None = Field(None, max_length=64, description="Plate number or object id (GET /files/{id}/objects)")


class FileLinksBody(BaseModel):
    links: list[FileLinkTargetIn] = Field(max_length=500)


async def _file_or_404(session: AsyncSession, file_id: FileId) -> UploadedFile:
    record = await session.get(UploadedFile, file_id)
    if record is None:
        raise HTTPException(404, f"File {file_id} not found")
    return record


@router.get("/{file_id}/links", summary="Models a pre-sliced file prints, or pre-sliced files that print a model",
            response_model=FileLinksOut, responses={404: {"description": "File not found"}},
            dependencies=[Depends(require_scope("files:read"))])
async def get_links(file_id: FileId, session: AsyncSession = Depends(get_session)) -> dict:
    """BIZ-392. Either side of a link: a .gcode / .gcode.3mf lists the models it `prints`; a model lists the pre-sliced files
    `printed_by` it. `completed_jobs` counts completed jobs (one per plate printed), a model's including its linked files'."""
    return await file_links.links_of(session, await _file_or_404(session, file_id))


@router.put("/{file_id}/links", summary="Set the library models a pre-sliced file prints", response_model=FileLinksOut,
            responses={404: {"description": "File not found"},
                       422: {"description": "Not a pre-sliced file, a listed file is missing or not a model, or a 3MF part is missing or unknown"}},
            dependencies=[Depends(require_scope("files:write"))])
async def put_links(file_id: FileId, body: FileLinksBody, session: AsyncSession = Depends(get_session)) -> dict:
    """Replace the whole set; an empty list unlinks every model. An STL links whole; a 3MF names the plate or object this
    file prints (a whole-file 3MF link made before that was required is kept while sent back unchanged)."""
    record = await _file_or_404(session, file_id)
    try:
        await file_links.set_links(session, record, [file_links.LinkTarget(t.model_file_id, t.target_kind, t.target_ref)
                                                     for t in body.links])
    except file_links.LinkError as e:
        raise HTTPException(422, str(e))
    return await file_links.links_of(session, record)


@router.get("/{file_id}/link-suggestions", summary="Library models a pre-sliced file seems to print",
            response_model=list[FileLinkSuggestionOut], responses={404: {"description": "File not found"}},
            dependencies=[Depends(require_scope("files:read"))])
async def get_link_suggestions(file_id: FileId, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Unlinked library models whose name starts a plate object label (`object`) or the file's own name (`filename`)."""
    return await file_links.suggestions(session, await _file_or_404(session, file_id))


# ---------- part names ----------

class FilePartIn(BaseModel):
    name: str = Field(max_length=255)
    target_kind: Literal["file", "3mf_plate", "3mf_object"] = "file"
    target_ref: str | None = Field(None, max_length=64, description="Plate number or object id (GET /files/{id}/objects)")


class FilePartsBody(BaseModel):
    parts: list[FilePartIn] = Field(max_length=2000)


def _part_out(link: PartFile, part: Part) -> dict:
    return {"part_id": part.id, "target_kind": link.target_kind, "target_ref": link.target_ref or None, "target_label": link.target_label,
            "name": part.name}


@router.get("/{file_id}/parts", summary="The parts a file makes", response_model=list[FilePartOut],
            responses={404: {"description": "File not found"}}, dependencies=[Depends(require_scope("files:read"))])
async def get_file_parts(file_id: FileId, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """The parts of the library the file makes (`target_kind: file`), or its plates and objects do. Empty when nobody said."""
    record = await _file_or_404(session, file_id)
    return [_part_out(*p) for p in await file_parts.parts_of(session, record.id)]


@router.put("/{file_id}/parts", summary="Name the parts a file makes", response_model=list[FilePartOut],
            responses={404: {"description": "File not found"},
                       422: {"description": "A blank name, a plate or object the file doesn't have, one named twice, or a part that isn't printed"}},
            dependencies=[Depends(require_scope("files:write"))])
async def put_file_parts(file_id: FileId, body: FilePartsBody, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Replace the whole set; an empty list removes every name. Give several objects the same name when together they are one
    part. The name of a part in the library links it (keeping its spelling); a new name adds a printed part. Taking a name off
    leaves the part in the library."""
    record = await _file_or_404(session, file_id)
    try:
        await file_parts.set_parts(session, record, [file_parts.PartName(p.name, p.target_kind, p.target_ref) for p in body.parts])
    except file_targets.TargetError as e:
        raise HTTPException(422, str(e))
    return [_part_out(*p) for p in await file_parts.parts_of(session, record.id)]


# ---------- folders ----------

class FolderCreate(BaseModel):
    path: str


@router.post(
    "/folders",
    status_code=201,
    response_model=FolderPathOut,
    summary="Create folder",
    responses={
        400: {"description": "Path escapes the library root"},
    },
    dependencies=[Depends(require_scope("files:write"))],
)
async def create_folder(body: FolderCreate) -> dict:
    """Create a directory in the library. Parent directories are created as needed."""
    library = config.get_library_dir()
    target = _safe_subpath(library, body.path)
    target.mkdir(parents=True, exist_ok=True)
    return {"path": "/" + target.relative_to(library).as_posix()}


@router.delete(
    "/folders",
    response_model=FolderDeletedOut,
    summary="Delete empty folder",
    responses={
        400: {"description": "Cannot delete the library root or Job Uploads folder"},
        404: {"description": "Folder not found"},
        409: {"description": "Folder is not empty"},
    },
    dependencies=[Depends(require_scope("files:write"))],
)
async def delete_folder(path: str) -> dict:
    """Delete an EMPTY folder. Refuses (409) if it contains any files or
    subfolders, and never deletes the library root."""
    library = config.get_library_dir()
    target = _safe_subpath(library, path)
    if target.resolve() == library.resolve():
        raise HTTPException(400, "Cannot delete the library root")
    if target.resolve() == (library / "Job Uploads").resolve():
        raise HTTPException(400, "The Job Uploads folder cannot be deleted")
    if not target.exists() or not target.is_dir():
        raise HTTPException(404, "Folder not found")
    if inside := sorted(p.name for p in target.iterdir()):          # by name: the library doesn't list every kind of file
        more = f" and {len(inside) - 3} more" if len(inside) > 3 else ""
        raise HTTPException(409, f"Folder is not empty. Remove what is in it first: {', '.join(inside[:3])}{more}")
    target.rmdir()
    return {"deleted": "/" + target.relative_to(library).as_posix()}


# ---------- rename / move ----------

class FilePatch(BaseModel):
    name: str | None = None
    folder: str | None = None


@router.patch(
    "/{file_id}",
    response_model=LibraryFileOut,
    summary="Rename or move file",
    responses={
        400: {"description": "Invalid filename or path escapes the library root"},
        404: {"description": "File not found"},
    },
    dependencies=[Depends(require_scope("files:write"))],
)
async def update_file(file_id: FileId, body: FilePatch,
                      session: AsyncSession = Depends(get_session)) -> dict:
    """Rename a file, move it to a different folder, or both. The destination folder
    is created if it does not exist. Filename path separators are stripped to prevent
    directory traversal."""
    f = await session.get(UploadedFile, file_id)
    if f is None:
        raise HTTPException(404, f"File {file_id} not found")
    if is_history_key(f.relative_path):
        raise HTTPException(409, f"{f.original_filename} is a job history file: it can't be renamed or moved")
    library = config.get_library_dir()
    store = get_library_store()
    src_key = f.relative_path
    new_folder = body.folder if body.folder is not None else f.folder
    # Strip all path components from the supplied name so that traversal
    # sequences like "../../../evil.stl" cannot escape the library root.
    if body.name is not None:
        new_name = Path(body.name).name
        if not new_name or new_name in (".", "..") or is_reserved_name(new_name):
            raise HTTPException(400, "Invalid filename")
    else:
        new_name = f.original_filename
    folder_abs = _safe_subpath(library, new_folder)
    folder_abs.mkdir(parents=True, exist_ok=True)
    rel_dir = folder_abs.relative_to(library).as_posix()
    dest_folder = "" if rel_dir == "." else rel_dir
    try:
        validate_key(join_key(dest_folder, new_name))
    except InvalidArtifactKey:
        raise HTTPException(400, "Invalid filename")
    on_disk = await _owns_file(session, store, f)
    # No-op when the target is the file's existing location: skip the move so we
    # don't collide with the file itself and rename it to "name (2).ext".
    if dest_folder == folder_key(src_key) and new_name == key_name(src_key):
        await session.commit()                                   # it may just have been found back on the disk
        tag_map = await _tags_for(session, [f.id])
        return _to_dict(f, tag_map.get(f.id, []), await _cache_for(session, [f.id]))
    taken = await _paths_in(session, dest_folder)
    if on_disk:
        dest_key = (await asyncio.to_thread(move_unique, store, src_key, dest_folder, new_name, taken)).key
    else:   # the bytes are gone: only the row follows
        dest_key = await asyncio.to_thread(unique_key, store, dest_folder, new_name, taken)
    moved_folder = folder_of(dest_key) != f.folder
    f.original_filename = key_name(dest_key)
    f.relative_path = dest_key
    f.folder = folder_of(dest_key)
    versions: list[tuple[str, str]] = []
    if moved_folder:   # its cached versions live "next to the model": they follow a move (not a rename)
        try:
            versions = await _move_versions_with(session, store, f.id, dest_folder)
        except HTTPException:
            if on_disk and await asyncio.to_thread(store.exists, dest_key) and not await asyncio.to_thread(store.exists, src_key):
                try:
                    await asyncio.to_thread(store.move, dest_key, src_key)   # the model goes back too: nothing moved, nothing committed
                except ArtifactError:
                    logger.exception("Couldn't put %s back at %s after a failed version move", dest_key, src_key)
            raise
    try:
        await session.commit()
    except BaseException:
        # The rows still say the old places: the files go back to them.
        await _move_back(store, [*([(dest_key, src_key)] if on_disk and dest_key != src_key else []), *versions])
        raise
    tag_map = await _tags_for(session, [f.id])
    return _to_dict(f, tag_map.get(f.id, []), await _cache_for(session, [f.id]))


async def _move_back(store: ArtifactStore, moved: list[tuple[str, str]]) -> None:
    """Undo moves, each (where it is now, where it came from). One that can't go back doesn't stop the others."""
    for now, before in reversed(moved):
        try:
            await asyncio.to_thread(store.move, now, before)
        except ArtifactError:
            logger.exception("Couldn't put %s back at %s", now, before)


async def _move_versions_with(session: AsyncSession, store: ArtifactStore, model_id: int, dest_folder: str) -> list[tuple[str, str]]:
    """Move the model's cached versions to its new folder. Returns what moved, for `_move_back` if the save fails."""
    rows = (await session.execute(
        select(UploadedFile).join(SlicedVersion, SlicedVersion.file_id == UploadedFile.id)
        .where(SlicedVersion.source_file_id == model_id)
    )).scalars().all()
    done: list[tuple[str, str]] = []
    try:
        for vf in rows:
            vsrc = vf.relative_path
            if is_history_key(vsrc):
                continue   # a saved slice in the job history store (BIZ-441) stays there, linked by row
            if folder_key(vsrc) == dest_folder or not await _owns_file(session, store, vf):
                continue   # gone, or already next to the model (don't rename it against itself)
            taken = await _paths_in(session, dest_folder)
            vdest = (await asyncio.to_thread(move_unique, store, vsrc, dest_folder, vf.original_filename, taken)).key
            done.append((vdest, vsrc))
            vf.original_filename, vf.relative_path, vf.folder = key_name(vdest), vdest, folder_of(vdest)
    except ArtifactError as exc:
        await _move_back(store, done)
        raise HTTPException(500, f"Couldn't move the model's sliced versions: {exc}") from exc
    return done


# ---------- delete ----------

@router.delete(
    "/{file_id}",
    response_model=FileDeletedOut,
    summary="Delete file",
    responses={
        404: {"description": "File not found"},
        409: {"description": "File (or a cached version being deleted with it) is referenced by an active job or a "
                            "project item, the model has library-side cached versions and `versions` wasn't given, "
                            "or the file is a job history file"},
    },
    dependencies=[Depends(require_scope("files:write"))],
)
async def delete_file(
    file_id: FileId,
    versions: Literal["delete", "keep"] | None = Query(None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Delete a library file. A model with cached sliced versions needs `versions`: `delete` removes them too,
    `keep` leaves them as standalone gcode (no longer linked to a model). Without it the answer is 409 listing them."""
    f = await session.get(UploadedFile, file_id)
    if f is None:
        raise HTTPException(404, f"File {file_id} not found")
    if is_history_key(f.relative_path):
        raise HTTPException(409, "Job history files are not library files and can't be deleted from the library")
    await _refuse_if_in_use(session, f)
    if f.missing and await _owns_file(session, get_library_store(), f):   # asked to remove a lost entry, not to delete a file
        await session.commit()
        raise HTTPException(409, f"{f.original_filename} {BACK}. Nothing was removed")
    # Saved slices in the job history (BIZ-441) are never deleted with their model: the FK unlinks them when the model's
    # row goes, and they stay as the job's record. Only legacy library-side versions follow `versions`.
    linked = (await session.execute(
        select(SlicedVersion, UploadedFile).join(UploadedFile, UploadedFile.id == SlicedVersion.file_id)
        .where(SlicedVersion.source_file_id == file_id, ~UploadedFile.in_history()).order_by(SlicedVersion.id)
    )).all()
    if linked and versions is None:
        raise HTTPException(409, {
            "message": "This model has cached sliced versions — delete them too, or keep them as standalone gcode",
            "versions": [{"id": v.id, "file_id": vf.id, "name": vf.original_filename, "folder": vf.folder}
                         for v, vf in linked],
        })
    doomed = [f]
    if linked and versions == "delete":
        for _, vf in linked:   # all or nothing: refuse before deleting anything
            await _refuse_if_in_use(session, vf)
        doomed += [vf for _, vf in linked]
    elif linked:   # keep: they stay as plain gcode, no longer linked to the model
        for v, _ in linked:
            v.source_file_id = None

    # A file that finished jobs printed can't lose its row (job history points at it): like a file that vanished from
    # disk (see LibraryScanner.scan), its bytes go and the row stays, marked missing.
    printed = set((await session.execute(
        select(Job.uploaded_file_id).where(Job.uploaded_file_id.in_([d.id for d in doomed])))).scalars().all())
    store, cache = get_library_store(), get_filecache_store()
    keys = [(d.id, d.relative_path if await _owns_file(session, store, d) else None, d.id not in printed) for d in doomed]
    for d in doomed:
        if d.id in printed:
            d.missing = d.removed = True                         # on purpose, so not a lost file; tags and part links go as with the others
            await session.execute(delete(PartFile).where(PartFile.file_id == d.id))
            await session.execute(delete(FileTag).where(FileTag.file_id == d.id))
            continue
        for link in (await session.execute(select(FileTag).where(FileTag.file_id == d.id))).scalars().all():
            await session.delete(link)
        await session.delete(d)
    await part_library.drop_stale_defaults(session)
    await session.commit()

    # Only touch the filesystem after the DB is committed — otherwise a commit failure (e.g. an unanticipated FK
    # reference) leaves the file deleted but the row still pointing at it.
    for did, key, row_gone in keys:
        # The rows are already committed: one unremovable file (a stale row with an invalid/escaping key, an I/O error)
        # must not turn the delete into a 500 or leave the remaining files behind.
        try:
            if key is not None:
                await asyncio.to_thread(store.delete, key, missing_ok=True)
        except ArtifactError:
            logger.exception("Couldn't remove library file %r of deleted record %s", key, did)
        if row_gone:   # a kept (missing) row keeps its thumbnails for the job history
            try:
                await asyncio.to_thread(cache.delete_prefix, str(did))
            except ArtifactError:
                logger.exception("Couldn't remove thumbnails of deleted record %s", did)
    return {"deleted": file_id, "deleted_versions": [d.id for d in doomed[1:]]}


BACK = "is back on the disk, so it is not lost any more"


async def _shares_path(session: AsyncSession, f: UploadedFile) -> bool:
    """Does another row, one that isn't missing, stand at this row's path? Then the file there is that row's. On a disk that ignores
    case, a path that differs only in that is the same one."""
    return await asyncio.to_thread(is_taken, get_library_store(), await paths_there(session), f.id, f.relative_path)


async def _owns_file(session: AsyncSession, store: ArtifactStore, f: UploadedFile, *, check: bool = False) -> bool:
    """Is there a file at this row's path, and is it this row's? Ask before moving, deleting or handing out what is there: another
    file may have taken the place of one that went missing. A missing row's file counts only when it holds the row's own bytes;
    it is back then, and no longer missing (caller commits). `check` compares the bytes for a row that isn't missing too."""
    if await _shares_path(session, f):
        return False
    if not f.missing and not check:
        try:
            return await asyncio.to_thread(store.exists, f.relative_path)
        except ArtifactError:
            return False
    fresh = await asyncio.to_thread(fresh_content_hash, store, f.relative_path, f.content_hash, f.size_bytes, f.mtime)
    if fresh is None or not f.content_hash or fresh[0] != f.content_hash:
        return False
    f.size_bytes, f.mtime, f.missing, f.removed = fresh[1], fresh[2], False, False
    return True


async def _paths_in(session: AsyncSession, folder_k: str) -> set[str]:
    """The paths library rows hold in a folder, those of missing files too: a file moved in doesn't take one of them."""
    return set((await session.execute(select(UploadedFile.relative_path).where(
        UploadedFile.folder == folder_of(join_key(folder_k, "x"))))).scalars())


async def _refuse_if_in_use(session: AsyncSession, f: UploadedFile) -> None:
    active = (await session.execute(
        select(Job.id).where(Job.uploaded_file_id == f.id,
                             Job.status.in_(ACTIVE_JOB_STATUSES | {JobStatus.SLICED})).limit(1)   # sliced: may be sliced again
    )).first()
    if active:
        raise HTTPException(409, f"{f.original_filename} is referenced by an active job")
    referenced = (await session.execute(
        select(ProjectItem.id).where(ProjectItem.file_id == f.id).limit(1)
    )).first()
    if referenced:
        raise HTTPException(409, f"{f.original_filename} is referenced by a project item")


# ---------- lost files and duplicates ----------

@router.get("/lost", summary="Files that are gone from the disk", response_model=list[LostFileOut], dependencies=[Depends(require_scope("files:read"))])
async def list_lost(session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Library entries whose file is not on the disk, each with what hangs on it (`used_by`) and library files that could be it:
    the same content (sha256), then the same name. `POST /{id}/repair` points one at a file, `DELETE /{id}` removes it. One whose file
    is back where it was (a drive that was away) is not lost any more, without a rescan."""
    await lost_files.unflag_returned(session, get_library_store())
    rows = await lost_files.lost(session)
    ids: list[int] = [r.id for r in rows]
    tags, cache, used = await _tags_for(session, ids), await _cache_for(session, ids), await lost_files.uses(session, ids)
    suggested = await lost_files.suggestions(session, rows)
    return [{"file": _to_dict(r, tags.get(r.id, []), cache), "used_by": used[r.id],
             "suggestions": [{"file_id": f.id, "filename": f.original_filename, "folder": f.folder, "size_bytes": f.size_bytes, "reason": why}
                             for f, why in suggested[r.id]]} for r in rows]


@router.get("/duplicates", summary="Files stored more than once", response_model=list[DuplicateFilesOut],
            dependencies=[Depends(require_scope("files:read"))])
async def list_duplicates(session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Library files with the same content (sha256) at more than one path, the most wasted space first. A report: copies can be on purpose."""
    groups = await lost_files.duplicates(session, get_library_store())
    ids: list[int] = [f.id for g in groups for f in g]
    tags, cache = await _tags_for(session, ids), await _cache_for(session, ids)
    return [{"content_hash": g[0].content_hash, "size_bytes": g[0].size_bytes, "files": [_to_dict(f, tags.get(f.id, []), cache) for f in g]}
            for g in groups]


class RepairBody(BaseModel):
    file_id: FileId = Field(description="The library file this lost entry is from now on")


@router.post("/{file_id}/repair", summary="Point a lost file at another library file", response_model=LibraryFileOut,
             responses={404: {"description": "File not found"},
                        409: {"description": "The entry isn't lost, the other file is not on the disk or in use by a running job, or both make different parts"},
                        422: {"description": "The other file is of another kind, or not a library file"}},
             dependencies=[Depends(require_scope("files:write"))])
async def repair_file(file_id: FileId, body: RepairBody, session: AsyncSession = Depends(get_session)) -> dict:
    """The lost entry keeps its id, tags, jobs, projects, parts and sliced versions, and takes over the other file where it is. The other
    file's own entry goes; what hung on it moves here. With other content it counts as a changed file: sliced versions read
    `source_changed`, and pre-sliced G-code has the other file's printer models."""
    entry, file = await _file_or_404(session, file_id), await _file_or_404(session, body.file_id)
    if file.id == entry.id or file.removed or is_history_key(file.relative_path) or is_history_key(entry.relative_path):
        raise HTTPException(422, "Choose another file of the library")
    if not entry.missing:
        raise HTTPException(409, f"{entry.original_filename} is not lost")
    store = get_library_store()
    if await _owns_file(session, store, entry):
        await session.commit()
        raise HTTPException(409, f"{entry.original_filename} {BACK}")
    if not await _owns_file(session, store, file):
        raise HTTPException(409, f"{file.original_filename} is not on the disk")
    await session.commit()                                       # it may just have been found back; don't hold the database while reading it
    scanner = LibraryScanner(session, config.get_library_dir(), config.get_filecache_dir(), library_store=store, filecache_store=get_filecache_store())
    try:
        gone = await lost_files.repair(session, scanner, entry, file)
    except lost_files.RepairConflict as e:
        raise HTTPException(409, str(e)) from e
    except lost_files.RepairError as e:
        raise HTTPException(422, str(e)) from e
    try:
        await asyncio.to_thread(get_filecache_store().delete_prefix, str(gone))
    except ArtifactError:
        logger.exception("Couldn't remove thumbnails of record %s, now part of %s", gone, file_id)
    queue_engine.wake()                                          # a queued job may have been waiting for this file
    entry = await _file_or_404(session, file_id)
    return _to_dict(entry, (await _tags_for(session, [file_id])).get(file_id, []), await _cache_for(session, [file_id]))


# ---------- tag assign / unassign ----------

class TagAssign(BaseModel):
    tag_id: TagId


@router.post(
    "/{file_id}/tags",
    response_model=FileTagLinkOut,
    summary="Assign tag to file",
    responses={
        404: {"description": "File or tag not found"},
    },
    dependencies=[Depends(require_scope("files:write"))],
)
async def add_file_tag(file_id: FileId, body: TagAssign,
                       session: AsyncSession = Depends(get_session)) -> dict:
    """Assign a tag to a file. Idempotent — no error if the tag is already assigned."""
    if await session.get(UploadedFile, file_id) is None:
        raise HTTPException(404, f"File {file_id} not found")
    if await session.get(Tag, body.tag_id) is None:
        raise HTTPException(404, f"Tag {body.tag_id} not found")
    existing = (await session.execute(
        select(FileTag).where(FileTag.file_id == file_id, FileTag.tag_id == body.tag_id)
    )).scalar_one_or_none()
    if existing is None:
        session.add(FileTag(file_id=file_id, tag_id=body.tag_id))
        await session.commit()
    return {"file_id": file_id, "tag_id": body.tag_id}


@router.delete("/{file_id}/tags/{tag_id}", summary="Remove tag from file", response_model=FileTagLinkOut,
              dependencies=[Depends(require_scope("files:write"))])
async def remove_file_tag(file_id: FileId, tag_id: TagId,
                          session: AsyncSession = Depends(get_session)) -> dict:
    """Remove a tag from a file. Idempotent — no error if the tag is not assigned."""
    link = (await session.execute(
        select(FileTag).where(FileTag.file_id == file_id, FileTag.tag_id == tag_id)
    )).scalar_one_or_none()
    if link is not None:
        await session.delete(link)
        await session.commit()
    return {"file_id": file_id, "tag_id": tag_id}


# ---------- rescan ----------

@router.post("/rescan", summary="Rescan library", response_model=RescanOut, dependencies=[Depends(require_scope("files:write"))])
async def rescan(session: AsyncSession = Depends(get_session)) -> dict:
    """Walk the library directory and sync the file index: new files are added, moved ones recognised by content (sha256), and entries
    whose file is gone flagged `missing`, never deleted (`GET /files/lost`)."""
    scanner = LibraryScanner(session, config.get_library_dir(), config.get_filecache_dir(),
                             library_store=get_library_store(), filecache_store=get_filecache_store())
    return await scanner.scan()


# ---------- slicing cache ----------

@router.get(
    "/{file_id}/sliced-versions",
    summary="List a model's cached sliced versions",
    response_model=list[SlicedVersionOut],
    responses={404: {"description": "File not found"}},
    dependencies=[Depends(require_scope("files:read"))],
)
async def list_sliced_versions(
    file_id: FileId, plate: int | None = None, provider_plugin_id: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """The cached slices of this model, newest first, optionally filtered by plate and producing plugin. Versions whose file is
    missing or damaged (BIZ-441) are left out. Each carries the settings it was sliced with and three flags: `source_changed` (the model
    changed since), `stale` (`true`/`false`/`null` = unknown — presets or OrcaSlicer changed since, with
    `stale_reasons`), and `printable_now` (an enabled printer of that make/model can take the file)."""
    model = await session.get(UploadedFile, file_id)
    if model is None:
        raise HTTPException(404, f"File {file_id} not found")
    q = (select(SlicedVersion, UploadedFile).join(UploadedFile, UploadedFile.id == SlicedVersion.file_id)
         .where(SlicedVersion.source_file_id == file_id, UploadedFile.missing.is_(False),
                UploadedFile.damaged.is_(False))
         .order_by(SlicedVersion.id.desc()))
    if plate is not None:
        q = q.where(SlicedVersion.plate_number == plate)
    if provider_plugin_id is not None:
        q = q.where(SlicedVersion.provider_plugin_id == provider_plugin_id)
    rows = (await session.execute(q)).all()
    printers = (await session.execute(select(Printer).where(Printer.enabled.is_(True)))).scalars().all()
    profiles = await slicer_profiles.resolve_many(session, list(printers))
    models_by_profile: dict[str, list[str]] = {}
    for m in await slicer_profiles.mapping_rows(session):       # the models whose slicer profile a version was sliced for
        models_by_profile.setdefault(m.machine_profile, [])
        if m.model_uuid not in models_by_profile[m.machine_profile]:
            models_by_profile[m.machine_profile].append(m.model_uuid)
    providers = {pid: slicing_provider_for(pid) for pid in {v.provider_plugin_id for v, _ in rows} if pid}
    fkeys = list(dict.fromkeys((v.provider_plugin_id, v.machine_preset, v.process_preset, tuple(v.filament_presets or []))
                              for v, _ in rows if v.provider_plugin_id is not None and providers.get(v.provider_plugin_id) is not None))
    results = await asyncio.gather(*(asyncio.to_thread(slice_cache.cached_fingerprint, m, pr, list(fl), providers[pid],
                                                       provider_id=pid) for pid, m, pr, fl in fkeys))
    fingerprints: dict[tuple, slice_cache.SlicerFingerprint] = dict(zip(fkeys, results))
    unknown = slice_cache.SlicerFingerprint(None, None)
    out = []
    for v, f in rows:
        fkey = (v.provider_plugin_id, v.machine_preset, v.process_preset, tuple(v.filament_presets or []))
        current = fingerprints.get(fkey, unknown)
        if v.slicer_pinned:   # sliced on a pinned engine: the default's upgrades never make it stale (BIZ-416)
            current = dataclasses.replace(current, slicer_version=v.slicer_version)
        stale, reasons = slice_cache.staleness(v.preset_content_hash, v.slicer_version, current)
        overrides = {k: val for k, val in (v.extra_config or {}).items() if k != "curr_bed_type"}
        out.append({
            "id": v.id, "file_id": f.id, "name": f.original_filename, "kind": sliced_kind(v.artifact_kind),
            "plate_number": v.plate_number, "machine_preset": v.machine_preset, "process_preset": v.process_preset,
            "filament_presets": v.filament_presets, "filament_type": v.filament_type,
            "filament_color": v.filament_color, "bed_type": (v.extra_config or {}).get("curr_bed_type"),
            "overrides": overrides, "estimated_seconds": v.estimated_seconds, "filament_grams": v.filament_grams,
            "created_at": v.created_at, "provider_plugin_id": v.provider_plugin_id,
            "source_changed": bool(model.content_hash) and model.content_hash != v.source_content_hash,
            "stale": stale, "stale_reasons": reasons,
            "model_uuids": models_by_profile.get(v.machine_preset, []),
            "printable_now": any(profiles[p.id].profile == v.machine_preset
                                 and slice_cache.nozzle_compatibility_reason(v, p) is None
                                 and model_targets.accepts_file(p.printer_type, f.original_filename)
                                 for p in printers),
        })
    return out


# ---------- plates / thumbnails ----------

@router.get(
    "/{file_id}/plates",
    response_model=FilePlatesOut,
    response_model_exclude_unset=True,
    summary="Get file plates",
    responses={
        404: {"description": "File not found"},
    },
    dependencies=[Depends(require_scope("files:read"))],
)
async def get_plates(file_id: FileId, session: AsyncSession = Depends(get_session)) -> dict:
    """Plate metadata extracted from the 3MF (estimated time, filament grams, thumbnail path)."""
    record = await session.get(UploadedFile, file_id)
    if record is None:
        raise HTTPException(404, f"File {file_id} not found")
    return {"filename": record.original_filename, "plates": record.plates or []}


@router.get(
    "/{file_id}/model-filaments",
    response_model=list[ModelFilamentOut],
    summary="Get 3MF model filaments",
    responses={
        404: {"description": "File not found"},
    },
    dependencies=[Depends(require_scope("files:read"))],
)
async def get_model_filaments(file_id: FileId, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Filament definitions embedded in the 3MF model XML (type, colour, vendor)."""
    from ...services.three_mf_parser import parse_model_filaments
    record = await session.get(UploadedFile, file_id)
    if record is None:
        raise HTTPException(404, f"File {file_id} not found")
    return await asyncio.to_thread(with_local_path, get_library_store(), record.relative_path, parse_model_filaments, [])


@router.get(
    "/{file_id}/objects",
    summary="List a 3MF's objects (BIZ-356)",
    response_model=list[ModelObjectOut],
    description="The objects of a .3mf, for picking project items: `[{id, name, instances}]`. Read by the 3mf.construct provider.",
    responses={404: {"description": "File not found"}, 422: {"description": "Not a 3MF, or the provider can't read it"},
               503: {"description": "No project builder is configured or it is unreachable"}},
    dependencies=[Depends(require_scope("files:read"))],
)
async def get_model_objects(file_id: FileId, session: AsyncSession = Depends(get_session)) -> list[dict]:
    from ...services.providers.construction import get_project_constructor
    from ...services.providers.contract import ErrorCode, ProviderError
    record = await session.get(UploadedFile, file_id)
    if record is None:
        raise HTTPException(404, f"File {file_id} not found")
    if not record.original_filename.lower().endswith(".3mf") or is_presliced_name(record.original_filename):
        raise HTTPException(422, f"{record.original_filename} is not a 3MF model")
    constructor = get_project_constructor()
    if constructor is None:
        raise HTTPException(503, "No project builder is configured (Settings -> Plugins)")
    try:
        objects = await asyncio.to_thread(with_local_path, get_library_store(), record.relative_path, lambda p: constructor.list_objects(Path(p)), None)
    except ProviderError as e:
        raise HTTPException(503 if e.code in (ErrorCode.UNREACHABLE, ErrorCode.NOT_READY) else 422, str(e)) from e
    if objects is None:
        raise HTTPException(404, f"{record.original_filename} is missing from disk")
    return [{"id": o.id, "name": o.name, "instances": o.instances} for o in objects]


@router.get(
    "/{file_id}/embedded-settings",
    response_model=list[EmbeddedSettingOut],
    summary="Get 3MF embedded settings",
    responses={
        404: {"description": "File not found"},
    },
    dependencies=[Depends(require_scope("files:read"))],
)
async def get_embedded_settings(file_id: FileId, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """OrcaSlicer project settings embedded in `Metadata/project_settings.config` inside the 3MF."""
    from ...services.three_mf_parser import parse_embedded_settings
    record = await session.get(UploadedFile, file_id)
    if record is None:
        raise HTTPException(404, f"File {file_id} not found")
    return await asyncio.to_thread(with_local_path, get_library_store(), record.relative_path, parse_embedded_settings, [])


@router.get(
    "/{file_id}/setting-translations",
    response_model=list[SettingTranslationOut],
    summary="Get the slicing provider's translations of a 3MF's settings",
    responses={404: {"description": "File not found"}},
    dependencies=[Depends(require_scope("files:read"))],
)
async def get_setting_translations(file_id: FileId, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """BIZ-385: which of the settings the 3MF's author changed the slicing provider renames, remaps, clamps or drops before
    slicing (e.g. a Bambu Studio value OrcaSlicer doesn't accept). Printer-independent; [] for G-code or none."""
    from ...services.slice_overrides import translations_for
    record = await session.get(UploadedFile, file_id)
    if record is None:
        raise HTTPException(404, f"File {file_id} not found")
    return await translations_for(record)


MAX_THUMBNAIL_BYTES = 4 * 1024 * 1024
_thumbnail_lock = asyncio.Lock()   # two saves at once must not delete each other's picture


@router.post(
    "/{file_id}/thumbnail",
    summary="Set an STL's thumbnail",
    response_model=LibraryFileOut,
    responses={
        404: {"description": "File not found"},
        409: {"description": "The file is lost"},
        413: {"description": "The picture is over 4 MB"},
        422: {"description": "Not an STL, or not a PNG"},
    },
    dependencies=[Depends(require_scope("files:write"))],
)
async def set_thumbnail(file_id: FileId, file: UploadFile, session: AsyncSession = Depends(get_session)) -> dict:
    """Make this PNG the STL's thumbnail, in place of the one it has: the old picture is deleted. It is kept until the model's
    content changes."""
    png = await file.read(MAX_THUMBNAIL_BYTES + 1)
    if len(png) > MAX_THUMBNAIL_BYTES:
        raise HTTPException(413, "The picture is over 4 MB")
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(422, "The thumbnail must be a PNG")
    store = get_filecache_store()
    folder = f"{file_id}/thumbnails"
    # Named by its content: a new picture has a new URL, so no browser goes on showing the old one.
    key = f"{folder}/view-{hashlib.sha256(png).hexdigest()[:12]}.png"
    async with _thumbnail_lock:
        record = await _file_or_404(session, file_id)
        if file_kind(record.original_filename) != "stl":
            raise HTTPException(422, f"{record.original_filename} is not an STL")
        if record.missing:
            raise HTTPException(409, f"{record.original_filename} is lost")
        await asyncio.to_thread(store.put, key, io.BytesIO(png), overwrite=True)
        plates = record.plates or [{"plate_number": 1, "estimated_time": 0, "filament_g": 0.0}]
        record.plates = [{**plates[0], "thumbnail_path": key}, *plates[1:]]
        await session.commit()
        try:
            await asyncio.to_thread(_delete_others, store, folder, key)
        except ArtifactError:
            logger.exception("Couldn't remove the old thumbnail of record %s", file_id)
    return _to_dict(record, (await _tags_for(session, [file_id])).get(file_id, []), await _cache_for(session, [file_id]))


def _delete_others(store: ArtifactStore, prefix: str, keep: str) -> None:
    for info in list(store.list(prefix)):
        if info.key != keep:
            store.delete(info.key, missing_ok=True)


@router.get(
    "/{file_id}/thumbnails/{filename}",
    summary="Serve plate thumbnail",
    responses={
        400: {"description": "Invalid thumbnail filename"},
        404: {"description": "File or thumbnail not found"},
    },
    dependencies=[Depends(require_scope("files:read"))],
)
async def get_thumbnail(file_id: FileId, filename: str,
                        session: AsyncSession = Depends(get_session)) -> StreamingResponse:
    """Return a PNG thumbnail for a specific plate. The filename is the basename
    of the thumbnail path from the plates list."""
    if await session.get(UploadedFile, file_id) is None:
        raise HTTPException(404, f"File {file_id} not found")
    try:   # validate_key refuses ".", ".." and empty segments exactly (not by substring), plus backslashes
        return await _artifact_response(get_filecache_store(), f"{file_id}/thumbnails/{filename}", "image/png")
    except InvalidArtifactKey:
        raise HTTPException(400, "Invalid filename")
    except ArtifactNotFound:
        raise HTTPException(404, "Thumbnail not found")


@router.get("/{file_id}/download", summary="Download raw file",
           dependencies=[Depends(require_scope("files:read"))])
async def download_file(file_id: FileId, session: AsyncSession = Depends(get_session)) -> StreamingResponse:
    """Serve the raw uploaded file (STL, 3MF, etc.) for client-side use."""
    f = await session.get(UploadedFile, file_id)
    if f is None:
        raise HTTPException(404, f"File {file_id} not found")
    if f.missing and not await _owns_file(session, get_library_store(), f):
        raise HTTPException(404, "File data not found")          # what is at its path is another file
    media_type = mimetypes.guess_type(f.original_filename)[0] or "application/octet-stream"
    try:
        return await _artifact_response(get_library_store(), f.relative_path, media_type, f.original_filename)
    except InvalidArtifactKey:
        raise HTTPException(400, "Invalid file path")
    except ArtifactNotFound:
        raise HTTPException(404, "File data not found")
