"""Create a project from held parts (BIZ-353).

A part that failed on `part_retry_limit` different printers is held on its project (BIZ-364: Reprint / Drop). This turns held parts
of one or more projects into a new project, so the fix-and-reprint work is its own trackable unit:

* each selected item becomes an item of the new project with its held quantity, copying what it is (file, kind / object / plate,
  packing rule, filament ask);
* its print group comes along: the source group's settings (eligible printers, process profiles, overrides, envelope, colour rule)
  are copied, the source's Default Group onto the new project's Default Group, other groups as new groups;
* customer, customer account and order carry over when every source shares them; otherwise the new project is internal;
* the new project starts in `planning` (nothing prints until someone queues it from the Builder);
* on the source the held parts are released as "moved" (like Drop they leave the source's outstanding work, but the failure log
  links to the project that took them via `job_item_failures.moved_to_project_id`).

Recombining partial "together" bundles across sets is not done (deferred in the design).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import inspect as sa_inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import rows_affected
from ..models import JobItemFailure, Project, ProjectGroup, ProjectGroupTarget, ProjectItem
from . import project_groups

# Columns of a project item that say what it is (copied); the rest is identity, progress or placement.
_ITEM_SKIP = {"id", "project_id", "quantity", "quantity_completed", "quantity_failed", "quantity_held", "group_id", "sort_order",
              "send_id", "source_app"}     # provenance of the slicer send that created the source item, not of these
_GROUP_SKIP = {"id", "project_id", "name", "sort_order", "is_default", "queue_position"}
_TARGET_SKIP = {"id", "group_id"}


async def list_held(session: AsyncSession) -> list[dict[str, Any]]:
    """Every project item with parts held for review, across all projects (oldest project first, then item order), with what a
    picker needs to tell them apart. Reads only."""
    from ..models import UploadedFile
    rows = (await session.execute(
        select(ProjectItem, Project, UploadedFile.original_filename, ProjectGroup.name)
        .join(Project, Project.id == ProjectItem.project_id)
        .outerjoin(UploadedFile, UploadedFile.id == ProjectItem.file_id)
        .outerjoin(ProjectGroup, ProjectGroup.id == ProjectItem.group_id)
        .where(ProjectItem.quantity_held > 0)
        .order_by(Project.created_at, Project.id, ProjectItem.sort_order, ProjectItem.id))).all()
    return [{"project_id": p.id, "project_name": p.name, "customer": p.customer or None, "item_id": i.id, "file_id": i.file_id,
             "file_name": fname or f"file #{i.file_id}", "quantity_held": i.quantity_held, "group_name": gname}
            for i, p, fname, gname in rows]


def _columns(model: type) -> list[str]:
    return [c.key for c in sa_inspect(model).mapper.column_attrs]


def _copy(src: object, model: type, skip: set[str]) -> dict[str, Any]:
    return {k: getattr(src, k) for k in _columns(model) if k not in skip}


def _shared(values: list[Any]) -> Any:
    """The one value every source has, else None."""
    return values[0] if values and all(v == values[0] for v in values) else None


async def create_from_held(session: AsyncSession, picks: list[tuple[int, int]], name: str | None) -> Project:
    """`picks`: (project_id, item_id) pairs, each item with parts held. Caller commits. 404 unknown, 409 nothing held."""
    if not picks:
        raise HTTPException(422, "Pick at least one held item")
    items: list[ProjectItem] = []
    for project_id, item_id in dict.fromkeys(picks):          # de-duplicated, order kept
        item = await session.get(ProjectItem, item_id)
        if item is None or item.project_id != project_id:
            raise HTTPException(404, f"Item {item_id} not found in project {project_id}")
        if not item.quantity_held:
            raise HTTPException(409, f"Nothing of item {item_id} is held")
        items.append(item)
    # Claim each item's held quantity before writing anything else: a conditional UPDATE, so a second request (double click,
    # client retry) or a Drop/Reprint that committed since this request read the item finds it changed and gets 409 instead of
    # duplicating the parts. The UPDATE also opens the write transaction, so later reads here are serialized behind it.
    held_qty: dict[int, int] = {}
    for item in items:
        seen = item.quantity_held
        claimed = rows_affected(await session.execute(
            update(ProjectItem).where(ProjectItem.id == item.id, ProjectItem.quantity_held == seen).values(quantity_held=0)))
        if claimed != 1:
            raise HTTPException(409, f"Item {item.id}'s held parts changed; reload and try again")
        held_qty[item.id] = seen
    sources: list[Project] = []
    for pid in dict.fromkeys(i.project_id for i in items):
        proj = await session.get(Project, pid)
        if proj is None:
            raise HTTPException(404, f"Project {pid} not found")
        sources.append(proj)

    now = datetime.now(timezone.utc).isoformat()
    customer_id = _shared([p.customer_id for p in sources])
    order_id = _shared([p.order_id for p in sources])
    customer = _shared([p.customer for p in sources]) or ""
    order_type = _shared([p.order_type for p in sources]) or "internal"
    if order_type == "customer" and not (customer or customer_id):
        order_type = "internal"
    default_name = (f"{sources[0].name} — held parts" if len(sources) == 1 else f"Held parts from {len(sources)} projects")
    new = Project(
        name=(name or "").strip() or default_name, customer=customer, customer_id=customer_id, order_id=order_id,
        order_type=order_type, on_hold=False, due_date=_shared([p.due_date for p in sources]), stage="planning",
        notes="Created from held parts of " + ", ".join(f"{p.name} (#{p.id})" for p in sources) + ".",
        created_at=now, updated_at=now)
    session.add(new)
    await session.flush()
    default = await project_groups.ensure_default_group(session, new.id)

    # Bring each source item's print group along (its eligible printers etc.), once per source group.
    group_map: dict[int | None, int] = {}
    default_taken = False
    next_order = 1
    for item in items:
        if item.group_id in group_map:
            continue
        src = await session.get(ProjectGroup, item.group_id) if item.group_id is not None else None
        if src is None or src.project_id != item.project_id:      # group_id has no FK: a stale id falls back to the default
            group_map[item.group_id] = default.id
            continue
        if src.is_default and not default_taken:
            target = default
            default_taken = True
            for k, v in _copy(src, ProjectGroup, _GROUP_SKIP).items():
                setattr(target, k, v)
        else:
            prefix = f"{next(p.name for p in sources if p.id == src.project_id)} · " if len(sources) > 1 else ""
            target = ProjectGroup(project_id=new.id, name=f"{prefix}{src.name}"[:255], sort_order=next_order, is_default=False,
                                  **_copy(src, ProjectGroup, _GROUP_SKIP))
            next_order += 1
            session.add(target)
            await session.flush()
        for t in await project_groups.targets_of(session, src.id):
            session.add(ProjectGroupTarget(group_id=target.id, **_copy(t, ProjectGroupTarget, _TARGET_SKIP)))
        group_map[item.group_id] = target.id

    for n, item in enumerate(items):
        session.add(ProjectItem(project_id=new.id, quantity=held_qty[item.id], quantity_completed=0, quantity_failed=0,
                                quantity_held=0, group_id=group_map[item.group_id], sort_order=n,
                                **_copy(item, ProjectItem, _ITEM_SKIP)))
        held = (await session.execute(select(JobItemFailure).where(
            JobItemFailure.project_item_id == item.id, JobItemFailure.resolution == "held"))).scalars().all()
        for jif in held:
            jif.resolution = "moved"
            jif.moved_to_project_id = new.id
        item.quantity_held = 0                                    # already 0 in the DB (claimed above); keep the ORM copy in step
    for p in sources:
        p.updated_at = now
    await session.flush()
    return new
