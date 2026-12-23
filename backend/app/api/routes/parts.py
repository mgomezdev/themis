"""The part library (`services/part_library.py`): parts that are printed, purchased or assembled, whether or not a file exists."""
from __future__ import annotations

from collections.abc import Sequence

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import require_scope
from ...database import get_session
from ...ids import FileId, PartId
from ...models import Part
from ...services import part_library
from ...services.library_scanner import file_kind
from ..schemas.common import DeletedOut
from ..schemas.literals import PartKind, PartTargetKind
from ..schemas.parts import PartContentsOut, PartOut
from .files import _thumb_url

router = APIRouter(prefix="/api/v1/parts", tags=["parts"])

# Part data is library data: whoever may read or change the files may read or change the parts made from them.
_read, _write = Depends(require_scope("files:read")), Depends(require_scope("files:write"))
_NOT_FOUND: dict = {404: {"description": "Part not found"}}


class _PartFields(BaseModel):
    part_number: str | None = Field(None, max_length=120)
    supplier: str | None = Field(None, max_length=255)
    url: str | None = Field(None, max_length=2000, description="http(s) only")
    unit_cost: float | None = Field(None, ge=0, le=1_000_000)
    notes: str | None = Field(None, max_length=10_000)

    @field_validator("part_number", "supplier", "url", "notes")
    @classmethod
    def _blank_is_none(cls, v: str | None) -> str | None:
        return (v or "").strip() or None

    @field_validator("url")
    @classmethod
    def _web_link(cls, v: str | None) -> str | None:
        if v is not None and not v.lower().startswith(("http://", "https://")):
            raise ValueError("A link starts with http:// or https://")
        return v


class PartCreate(_PartFields):
    name: str = Field(max_length=255)
    kind: PartKind = "printed"


class PartPatch(_PartFields):
    """Only the fields sent change."""
    name: str | None = Field(None, max_length=255)
    kind: PartKind | None = None
    default_file_id: FileId | None = Field(None, description="One of the part's files, or null for none")


class PartFileIn(BaseModel):
    file_id: FileId
    target_kind: PartTargetKind = "file"
    target_ref: str | None = Field(None, max_length=64, description="Plate number or object id (GET /files/{id}/objects)")


class PartFilesBody(BaseModel):
    files: list[PartFileIn] = Field(max_length=2000)


class PartComponentIn(BaseModel):
    part_id: PartId
    quantity: int = Field(1, ge=1, le=10_000)


class PartComponentsBody(BaseModel):
    components: list[PartComponentIn] = Field(max_length=2000)


async def _part_or_404(session: AsyncSession, part_id: PartId) -> Part:
    part = await session.get(Part, part_id)
    if part is None:
        raise HTTPException(404, f"Part {part_id} not found")
    return part


def _http(e: part_library.PartError) -> HTTPException:
    return HTTPException(409 if isinstance(e, part_library.PartConflict) else 422, str(e))


async def _out(session: AsyncSession, parts: Sequence[Part]) -> list[dict]:
    ids = [p.id for p in parts]
    files = await part_library.files_by_part(session, ids)
    components = await part_library.components_of(session, ids)
    used = await part_library.used_in(session, ids)
    return [{
        "id": p.id, "name": p.name, "kind": p.kind, "part_number": p.part_number, "supplier": p.supplier, "url": p.url,
        "unit_cost": p.unit_cost, "notes": p.notes, "default_file_id": p.default_file_id,
        "files": [{
            "file_id": f.id, "filename": f.original_filename, "folder": f.folder, "kind": file_kind(f.original_filename),
            "missing": f.missing, "is_default": f.id == p.default_file_id, "thumbnail_url": _thumb_url(f),
            "targets": [{"target_kind": t.target_kind, "target_ref": t.target_ref or None, "target_label": t.target_label} for t in links],
        } for f, links in files.get(p.id, [])],
        "components": [{"id": c.id, "name": c.name, "kind": c.kind, "quantity": q} for c, q in components.get(p.id, [])],
        "used_in": [{"id": a.id, "name": a.name, "kind": a.kind} for a in used.get(p.id, [])],
        "created_at": p.created_at, "updated_at": p.updated_at,
    } for p in parts]


async def _one(session: AsyncSession, part_id: PartId) -> dict:
    session.expire_all()                                         # links and defaults may have changed under the loaded rows
    return (await _out(session, [await _part_or_404(session, part_id)]))[0]


@router.get("", summary="List the part library", response_model=list[PartOut], dependencies=[_read])
async def list_parts(kind: PartKind | None = None,
                     search: str | None = Query(None, max_length=255, description="In the name, part number or supplier"),
                     session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Every part, A to Z, with its files, contents and where it is used."""
    query = select(Part).order_by(Part.name_key)
    if kind:
        query = query.where(Part.kind == kind)
    parts = list((await session.execute(query)).scalars())
    if search and search.strip():
        q = part_library.name_key(search)
        parts = [p for p in parts if any(q in (v or "").casefold() for v in (p.name_key, p.part_number, p.supplier))]
    return await _out(session, parts)


@router.post("", status_code=201, summary="Add a part", response_model=PartOut, dependencies=[_write],
             responses={409: {"description": "There is already a part with that name"}, 422: {"description": "A blank name or a bad value"}})
async def create_part(body: PartCreate, session: AsyncSession = Depends(get_session)) -> dict:
    """A part needs a name and nothing else: link files or contents later, or never."""
    try:
        part = await part_library.save(session, Part(**body.model_dump(), created_at=part_library.now_iso()))
    except part_library.PartError as e:
        raise _http(e)
    return await _one(session, part.id)


@router.get("/{part_id}", summary="Get a part", response_model=PartOut, responses=_NOT_FOUND, dependencies=[_read])
async def get_part(part_id: PartId, session: AsyncSession = Depends(get_session)) -> dict:
    return await _one(session, part_id)


@router.patch("/{part_id}", summary="Change a part", response_model=PartOut, dependencies=[_write],
              responses={**_NOT_FOUND, 409: {"description": "The name is taken, or the part's files or contents don't fit the new kind"},
                         422: {"description": "A blank name, a bad value, or a default that isn't one of the part's files"}})
async def update_part(part_id: PartId, body: PartPatch, session: AsyncSession = Depends(get_session)) -> dict:
    part = await _part_or_404(session, part_id)
    sent = body.model_dump(include=body.model_fields_set)
    for required in ("name", "kind"):
        if sent.get(required, "") is None:
            raise HTTPException(422, f"{required} can't be null")
    for key, value in sent.items():
        setattr(part, key, value)
    try:
        await part_library.save(session, part)
    except part_library.PartError as e:
        raise _http(e)
    return await _one(session, part_id)


@router.delete("/{part_id}", summary="Delete a part", response_model=DeletedOut, dependencies=[_write],
               responses={**_NOT_FOUND, 409: {"description": "An assembly uses it"}})
async def delete_part(part_id: PartId, session: AsyncSession = Depends(get_session)) -> dict:
    """The files that make it stay in the library, and projects keep what they already hold."""
    try:
        await part_library.remove(session, await _part_or_404(session, part_id))
    except part_library.PartError as e:
        raise _http(e)
    return {"deleted": part_id}


@router.put("/{part_id}/files", summary="Set the files that make a part", response_model=PartOut, dependencies=[_write],
            responses={**_NOT_FOUND, 409: {"description": "A file already makes another part, or the part isn't printed"},
                       422: {"description": "A file, plate or object that isn't in the library"}})
async def put_part_files(part_id: PartId, body: PartFilesBody, session: AsyncSession = Depends(get_session)) -> dict:
    """Replace the whole set; an empty list unlinks every file. List a file several times to use several of its objects together."""
    part = await _part_or_404(session, part_id)
    try:
        await part_library.set_files(session, part, [part_library.FileLinkIn(f.file_id, f.target_kind, f.target_ref) for f in body.files])
    except part_library.PartError as e:
        raise _http(e)
    return await _one(session, part_id)


@router.put("/{part_id}/components", summary="Set what an assembly is made of", response_model=PartOut, dependencies=[_write],
            responses={**_NOT_FOUND, 409: {"description": "The part isn't an assembly, or would end up inside itself"},
                       422: {"description": "An unknown part, or one listed twice"}})
async def put_part_components(part_id: PartId, body: PartComponentsBody, session: AsyncSession = Depends(get_session)) -> dict:
    """Replace the whole list, in order. A component can be an assembly itself."""
    part = await _part_or_404(session, part_id)
    try:
        await part_library.set_components(session, part, [(c.part_id, c.quantity) for c in body.components])
    except part_library.PartError as e:
        raise _http(e)
    return await _one(session, part_id)


@router.get("/{part_id}/contents", summary="What choosing a part brings into a project", response_model=PartContentsOut,
            responses=_NOT_FOUND, dependencies=[_read])
async def get_part_contents(part_id: PartId, session: AsyncSession = Depends(get_session)) -> dict:
    """The part itself, or every printed and purchased part in an assembly at any depth, with totals for one. A printed part says
    which file to use, which others there are, and with none is still listed."""
    part = await _part_or_404(session, part_id)
    return {"part_id": part.id, "name": part.name, "kind": part.kind, "lines": [{
        "part_id": line.part.id, "name": line.part.name, "kind": line.part.kind, "quantity": line.quantity,
        "unit_cost": line.part.unit_cost, "file_id": line.file_id,
        "files": [{"file_id": c.file.id, "filename": c.file.original_filename, "folder": c.file.folder,
                   "kind": file_kind(c.file.original_filename), "is_default": c.file.id == line.part.default_file_id,
                   "usable": c.usable, "items": [{"kind": s.kind, "source_ref": s.ref, "label": s.label} for s in c.sources]}
                  for c in line.choices],
    } for line in await part_library.contents(session, part)]}
