"""Reprint a project exactly (an old customer order, weeks later).

A reprint is a new `planning` project, never an edit of the old one: the picked items with the picked quantities, their print
groups copied (overrides, envelope, packing rule, colour rule, eligible printers), and, for each item, the filament and printer it
actually printed with prefilled from the latest job that carried it (completed ones first) (`print_snapshot`, saved at print start):

* the item's filament ask becomes the printed slot's full tuple (manufacturer, type, subtype, colour) when exactly one printed
  filament satisfies the item's own ask;
* a group's eligible printers become "any printer of the model it printed on" with the process profile and overrides it printed
  with, when every picked item of the group has a snapshot and they agree on one model, one profile and the same overrides;
* anything without a snapshot (printed before snapshots existed, or never printed) keeps the item's own ask and its group's own
  targets, and the preview says so.

Everything prefilled is an ordinary project field, editable in the Builder; the new project queues through the normal path. The
source project, its items, groups and jobs are only read."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..models import Job, JobDetail, Printer, PrinterModelRecord, Project, ProjectGroup, ProjectGroupTarget, ProjectItem, UploadedFile
from . import filament_tuple as ft, print_snapshot, project_groups
from .held_projects import _GROUP_SKIP, _ITEM_SKIP, _TARGET_SKIP, _copy
from .job_details import CORE_ORIGIN
from .project_groups import MODEL_PREFIX


@dataclass
class Plan:
    """What a reprint of one item would carry."""
    item: ProjectItem
    file_name: str
    ask: ft.FilamentTuple                 # the ask the new item gets
    source: str                           # "snapshot": filament from what printed; "item": the item's own ask
    job_id: int | None = None             # the completed job the snapshot came from
    printer_name: str | None = None
    model_uuid: str | None = None
    process_profile: str | None = None
    snapshot: dict[str, Any] | None = field(default=None, repr=False)


def _ask_of(item: ProjectItem) -> ft.FilamentTuple:
    return ft.FilamentTuple.of(item.ask_manufacturer, item.ask_type, item.ask_subtype, item.ask_color)


def _carries(job: Job, item_id: int) -> bool:
    try:
        quantities = json.loads(job.project_item_quantities or "{}")
    except (TypeError, ValueError):
        return False
    return isinstance(quantities, dict) and int(quantities.get(str(item_id)) or 0) > 0


async def plan(session: AsyncSession, project: Project) -> list[Plan]:
    """One plan per item of `project`, in item order. Reads only."""
    items = list((await session.execute(select(ProjectItem).where(ProjectItem.project_id == project.id)
                                        .order_by(ProjectItem.sort_order, ProjectItem.id))).scalars())
    # Jobs that reached the printer: completed ones first (latest first), then any other that started printing (failed, still
    # printing, a cancelled print) -- its snapshot is still what that plate printed with.
    reached = select(Job).where(Job.project_id == project.id,
                                or_(Job.status == JobStatus.COMPLETE, Job.printed_on_printer_id.is_not(None)))
    jobs = list((await session.execute(reached.order_by(
        (Job.status == JobStatus.COMPLETE).desc(), Job.completed_at.desc(), Job.id.desc()))).scalars())
    snaps: dict[int, dict[str, Any]] = {}
    if jobs:
        for d in (await session.execute(select(JobDetail).where(
                JobDetail.job_id.in_([j.id for j in jobs]), JobDetail.field == print_snapshot.FIELD,
                JobDetail.origin == CORE_ORIGIN, JobDetail.status == "ok"))).scalars():
            if isinstance(d.value, dict):
                snaps[d.job_id] = d.value
    names = {f.id: f.original_filename for f in (await session.execute(select(UploadedFile).where(
        UploadedFile.id.in_({i.file_id for i in items})))).scalars()} if items else {}
    out: list[Plan] = []
    for item in items:
        own = _ask_of(item)
        p = Plan(item=item, file_name=names.get(item.file_id, f"file #{item.file_id}"), ask=own, source="item")
        carrying = [j for j in jobs if _carries(j, item.id)]
        job = next((j for j in carrying if j.id in snaps), carrying[0] if carrying else None)
        if job is not None:
            p.job_id = job.id
            snap = snaps.get(job.id)
            if snap is not None:
                p.snapshot = snap
                p.printer_name, p.model_uuid = snap.get("printer_name"), snap.get("model_uuid")
                p.process_profile = snap.get("process_profile")
                printed = print_snapshot.item_filament(snap, own)
                if printed is not None and ft.validate_ask(printed) is None:
                    p.ask, p.source = printed, "snapshot"
            elif job.printed_on_printer_id is not None:          # printed before snapshots: only which printer is known
                printer = await session.get(Printer, job.printed_on_printer_id)
                if printer is not None:
                    p.printer_name, p.model_uuid = printer.name, printer.model_uuid
        out.append(p)
    return out


async def model_labels(session: AsyncSession, uuids: set[str]) -> dict[str, str]:
    if not uuids:
        return {}
    rows = (await session.execute(select(PrinterModelRecord).where(PrinterModelRecord.id.in_(uuids)))).scalars()
    return {r.id: _label(r.manufacturer_name, r.display_name) for r in rows}


def _label(manufacturer: str, model: str) -> str:
    """ "Elegoo Centauri Carbon"; a model name that already starts with its maker is not prefixed twice ("Mock Printer")."""
    if manufacturer and not model.casefold().startswith(manufacturer.casefold()):
        return f"{manufacturer} {model}".strip()
    return model or manufacturer


@dataclass(frozen=True)
class PrintedOn:
    target_key: str
    process_profile: str
    group_overrides: dict[str, Any] | None       # what generation put on the job (`jobs.overrides` = the group's)
    target_overrides: dict[str, Any] | None      # the per-target overrides (`job_printer_configs.overrides`)


def _group_target(plans: list[Plan]) -> PrintedOn | None:
    """What every picked item of one group printed on and with, or None when one has no snapshot or they do not all agree (model,
    profile and both override sets)."""
    if not plans or any(p.snapshot is None for p in plans):
        return None
    seen = {json.dumps([p.model_uuid, p.process_profile or "", (p.snapshot or {}).get("job_overrides"),
                        (p.snapshot or {}).get("config_overrides")], sort_keys=True) for p in plans}
    if len(seen) != 1:
        return None
    model_uuid, profile, job_ov, cfg_ov = json.loads(next(iter(seen)))
    if not model_uuid:
        return None
    return PrintedOn(f"{MODEL_PREFIX}{model_uuid}", profile, job_ov or None, cfg_ov or None)


async def create(session: AsyncSession, project_id: int, picks: list[tuple[int, int]], name: str | None) -> Project:
    """`picks`: (item_id, quantity) of `project_id`'s items. Caller commits. 404 unknown project/item, 422 empty or quantity < 1."""
    source = await session.get(Project, project_id)
    if source is None:
        raise HTTPException(404, "Project not found")
    if not picks:
        raise HTTPException(422, "Pick at least one item to reprint")
    qty: dict[int, int] = {}
    for item_id, quantity in picks:
        if quantity < 1:
            raise HTTPException(422, f"Item {item_id}: quantity must be at least 1")
        qty[item_id] = quantity
    plans = {p.item.id: p for p in await plan(session, source)}
    for item_id in qty:
        if item_id not in plans:
            raise HTTPException(404, f"Item {item_id} not found in project {project_id}")
    picked = [plans[i] for i in plans if i in qty]           # source order, not pick order

    now = datetime.now(timezone.utc).isoformat()
    new = Project(name=(name or "").strip() or f"{source.name} — reprint"[:255], customer=source.customer,
                  customer_id=source.customer_id, order_type=source.order_type, on_hold=False, stage="planning",
                  notes=f"Reprint of {source.name} (#{source.id}).", created_at=now, updated_at=now)
    session.add(new)
    await session.flush()
    default = await project_groups.ensure_default_group(session, new.id)

    by_group: dict[int | None, list[Plan]] = {}
    for p in picked:
        by_group.setdefault(p.item.group_id, []).append(p)
    group_map: dict[int | None, int] = {}
    next_order = 1
    for group_id, members in by_group.items():
        src = await session.get(ProjectGroup, group_id) if group_id is not None else None
        if src is None or src.project_id != project_id:      # group_id has no FK: a stale id lands in the default group
            group_map[group_id] = default.id
            continue
        if src.is_default:
            target = default
            for k, v in _copy(src, ProjectGroup, _GROUP_SKIP).items():
                setattr(target, k, v)
        else:
            target = ProjectGroup(project_id=new.id, name=src.name, sort_order=next_order, is_default=False,
                                  **_copy(src, ProjectGroup, _GROUP_SKIP))
            next_order += 1
            session.add(target)
            await session.flush()
        printed_on = _group_target(members)
        if printed_on is not None:                           # the settings it printed with win over the group's current ones
            target.overrides = printed_on.group_overrides
            session.add(ProjectGroupTarget(group_id=target.id, target_key=printed_on.target_key,
                                           process_profile=printed_on.process_profile, overrides=printed_on.target_overrides,
                                           sort_order=0))
        else:
            for t in await project_groups.targets_of(session, src.id):
                session.add(ProjectGroupTarget(group_id=target.id, **_copy(t, ProjectGroupTarget, _TARGET_SKIP)))
        group_map[group_id] = target.id

    for n, p in enumerate(picked):
        fields = _copy(p.item, ProjectItem, _ITEM_SKIP)
        fields.update(ask_manufacturer=p.ask.manufacturer, ask_type=p.ask.type, ask_subtype=p.ask.subtype, ask_color=p.ask.color)
        session.add(ProjectItem(project_id=new.id, quantity=qty[p.item.id], quantity_completed=0, quantity_failed=0,
                                quantity_held=0, group_id=group_map[p.item.group_id], sort_order=n, **fields))
    await session.flush()
    return new
