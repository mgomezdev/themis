"""Reprint a project exactly (an old customer order, weeks later).

A reprint is a new `planning` project, never an edit of the old one: the picked items with the picked quantities, their print
groups copied (overrides, envelope, packing rule, colour rule, eligible printers), and, for each item, the filament and printer it
actually printed with, prefilled from the snapshot saved when it printed (`print_snapshot`): the latest completed job carrying the
item that has one, else the latest job that reached a printer.

* The item's filament ask becomes the printed slot's full tuple (manufacturer, type, subtype, colour): the plate's one filament, or
  on a multi-filament plate the one its ask *at print time* singles out (`print_snapshot.item_filament`). `source` = `snapshot`.
  A snapshot that singles out none keeps the item's own ask, `source` = `no_match`; no snapshot at all, `source` = `item`.
* A group's eligible printers become "any printer of the model it printed on" with the process profile, overrides, filament
  profile and multi-colour map it printed with, when every picked item of the group has a snapshot and they all agree. Otherwise
  the group keeps its own targets and settings.

Everything prefilled is an ordinary project field, editable in the Builder; the new project queues through the normal path. The
source project, its items, groups and jobs are only read (no default group is created on it either)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..ids import GroupId, PrinterId
from ..models import Job, JobDetail, Printer, PrinterModelRecord, Project, ProjectGroup, ProjectGroupTarget, ProjectItem, UploadedFile
from . import filament_tuple as ft, print_snapshot, project_groups
from .held_projects import _GROUP_SKIP, _ITEM_SKIP, _TARGET_SKIP, _copy
from .job_details import CORE_ORIGIN
from .project_groups import MODEL_PREFIX

SNAPSHOT, NO_MATCH, ITEM = "snapshot", "no_match", "item"


@dataclass
class Plan:
    """What a reprint of one item would carry."""
    item: ProjectItem
    file_name: str
    ask: ft.FilamentTuple                 # the ask the new item gets
    source: str                           # SNAPSHOT | NO_MATCH | ITEM (see the module doc)
    group: ProjectGroup | None = None     # the source group whose settings come along (a missing/stale id: the default group)
    job_id: int | None = None             # the job the printer details came from
    printer_name: str | None = None
    model_uuid: str | None = None
    process_profile: str | None = None
    snapshot: dict[str, Any] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class PrintedOn:
    target_key: str
    process_profile: str
    group_overrides: dict[str, Any] | None       # what generation put on the job (`jobs.overrides` = the group's)
    target_overrides: dict[str, Any] | None      # the per-target overrides (`job_printer_configs.overrides`)
    filament_profile: str | None
    filament_map: list[Any] | None


def _ask_of(item: ProjectItem) -> ft.FilamentTuple:
    return ft.FilamentTuple.of(item.ask_manufacturer, item.ask_type, item.ask_subtype, item.ask_color)


def _carries(job: Job, item_id: int) -> bool:
    try:
        quantities = json.loads(job.project_item_quantities or "{}")
    except (TypeError, ValueError):
        return False
    try:
        return isinstance(quantities, dict) and int(quantities.get(str(item_id)) or 0) > 0
    except (TypeError, ValueError):
        return False


async def source_groups(session: AsyncSession, project_id: int) -> tuple[dict[GroupId, ProjectGroup], ProjectGroup | None]:
    """The project's groups by id and its default group, read without creating anything."""
    groups = {g.id: g for g in (await session.execute(select(ProjectGroup).where(ProjectGroup.project_id == project_id))).scalars()}
    return groups, next((g for g in groups.values() if g.is_default), None)


async def plan(session: AsyncSession, project: Project) -> list[Plan]:
    """One plan per item of `project`, in item order. Reads only."""
    items = list((await session.execute(select(ProjectItem).where(ProjectItem.project_id == project.id)
                                        .order_by(ProjectItem.sort_order, ProjectItem.id))).scalars())
    groups, default = await source_groups(session, project.id)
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
    printers: dict[PrinterId, Printer] = {pr.id: pr for pr in (await session.execute(select(Printer).where(Printer.id.in_(
        {j.printed_on_printer_id for j in jobs if j.printed_on_printer_id is not None})))).scalars()} if jobs else {}
    names = {f.id: f.original_filename for f in (await session.execute(select(UploadedFile).where(
        UploadedFile.id.in_({i.file_id for i in items})))).scalars()} if items else {}
    out: list[Plan] = []
    for item in items:
        own = _ask_of(item)
        group = groups.get(item.group_id) if item.group_id is not None else None
        p = Plan(item=item, file_name=names.get(item.file_id, f"file #{item.file_id}"), ask=own, source=ITEM,
                 group=group or default)
        carrying = [j for j in jobs if _carries(j, item.id)]
        job = next((j for j in carrying if j.id in snaps), carrying[0] if carrying else None)
        if job is not None:
            p.job_id = job.id
            snap = snaps.get(job.id)
            if snap is not None:
                p.snapshot = snap
                p.printer_name, p.model_uuid = snap.get("printer_name"), snap.get("model_uuid")
                p.process_profile = snap.get("process_profile")
                printed = print_snapshot.item_filament(snap, item.id)
                if printed is not None and ft.validate_ask(printed) is None:
                    p.ask, p.source = printed, SNAPSHOT
                else:
                    p.source = NO_MATCH
            elif job.printed_on_printer_id is not None:          # printed before snapshots: only which printer is known
                printer = printers.get(PrinterId(job.printed_on_printer_id))  # (not its model then: it may have changed since)
                if printer is not None:
                    p.printer_name = printer.name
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


def _group_target(plans: list[Plan]) -> PrintedOn | None:
    """What every picked item of one group printed on and with, or None when one has no snapshot or they do not all agree (model,
    profile, overrides, filament profile and colour map)."""
    if not plans or any(p.snapshot is None for p in plans):
        return None
    seen = {json.dumps([p.model_uuid, p.process_profile or ""] + [(p.snapshot or {}).get(k) for k in (
        "job_overrides", "config_overrides", "filament_profile", "filament_map")], sort_keys=True) for p in plans}
    if len(seen) != 1:
        return None
    model_uuid, profile, job_ov, cfg_ov, fil_profile, fil_map = json.loads(next(iter(seen)))
    if not model_uuid:
        return None
    if fil_map:
        fil_map = _exact_map(fil_map, plans[0].snapshot or {})
        if fil_map is None:
            return None
    return PrintedOn(f"{MODEL_PREFIX}{model_uuid}", profile, job_ov or None, cfg_ov or None, fil_profile or None, fil_map or None)


def printed_groups(plans: list[Plan]) -> set[int | None]:
    """The groups (by source group id) whose settings a reprint of all of `plans` restores as printed (see `_group_target`)."""
    by_group: dict[int | None, list[Plan]] = {}
    for p in plans:
        by_group.setdefault(p.group.id if p.group is not None else None, []).append(p)
    return {g for g, members in by_group.items() if _group_target(members) is not None}


def _exact_map(fil_map: list[Any], snapshot: dict[str, Any]) -> list[Any] | None:
    """The multi-colour map as printed: each colour asks for the exact filament that fed it (the configured ask may have been loose),
    and slot pins are dropped (the target is now any printer of the model, whose slots hold other spools). None when a colour's
    printed filament is not on record."""
    printed = {e.get("model_filament"): e for e in snapshot.get("filaments") or [] if isinstance(e, dict)}
    out: list[Any] = []
    for n, entry in enumerate(fil_map, start=1):
        if not isinstance(entry, dict):
            return None
        mf = entry.get("model_filament")
        used = printed.get(mf if mf is not None else n)
        if used is None:
            return None
        t = print_snapshot.filament_of(used)
        if t.type and not t.subtype:
            t = ft.FilamentTuple(t.manufacturer, t.type, ft.STANDARD, t.color)
        exact = {k: v for k, v in entry.items() if k != "tool_index"}
        exact.update(filament_manufacturer=t.manufacturer, filament_type=t.type, filament_subtype=t.subtype, filament_color=t.color)
        out.append(exact)
    return out


async def create(session: AsyncSession, project_id: int, picks: list[tuple[int, int]], name: str | None) -> Project:
    """`picks`: (item_id, quantity) of `project_id`'s items. Caller commits. 404 unknown project/item, 422 empty, a quantity < 1 or
    an item picked twice."""
    source = await session.get(Project, project_id)
    if source is None:
        raise HTTPException(404, "Project not found")
    if not picks:
        raise HTTPException(422, "Pick at least one item to reprint")
    qty: dict[int, int] = {}
    for item_id, quantity in picks:
        if quantity < 1:
            raise HTTPException(422, f"Item {item_id}: quantity must be at least 1")
        if item_id in qty:
            raise HTTPException(422, f"Item {item_id} is picked twice")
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

    by_group: dict[GroupId | None, list[Plan]] = {}
    for p in picked:
        by_group.setdefault(p.group.id if p.group is not None else None, []).append(p)
    group_map: dict[GroupId | None, GroupId] = {}
    next_order = 1
    for group_id, members in by_group.items():
        src = members[0].group
        if src is None:                                      # the source has no groups at all: nothing to copy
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
                                           filament_profile=printed_on.filament_profile, filament_map=printed_on.filament_map,
                                           sort_order=0))
        else:
            for t in await project_groups.targets_of(session, src.id):
                session.add(ProjectGroupTarget(group_id=target.id, **_copy(t, ProjectGroupTarget, _TARGET_SKIP)))
        group_map[group_id] = target.id

    for n, p in enumerate(picked):
        fields = _copy(p.item, ProjectItem, _ITEM_SKIP)
        fields.update(ask_manufacturer=p.ask.manufacturer, ask_type=p.ask.type, ask_subtype=p.ask.subtype, ask_color=p.ask.color)
        session.add(ProjectItem(project_id=new.id, quantity=qty[p.item.id], quantity_completed=0, quantity_failed=0,
                                quantity_held=0, group_id=group_map[p.group.id if p.group is not None else None], sort_order=n,
                                **fields))
    await session.flush()
    return new
