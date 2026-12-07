"""What a job printed with, saved when it starts printing, so the order can be reprinted exactly later.

`capture` reads the printer, the job, its config for that printer and its project items at print start and returns a neutral dict
(no vendor or plugin names): the printer and its model, the process profile the slice resolved to ("" for a pre-sliced file, which
no profile touched), the overrides, the multi-colour routing, the filament tuple of each slot that fed the print, and each project
item's own filament ask as it was then. `mark_printing` stores it as the job detail `print_snapshot` (origin `core`) in the same
transaction as `status=printing`; a failure to build it is logged and never blocks the print start. `item_filament` answers, for
one project item on that plate, which printed filament was its own."""
from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Job, JobPrinterConfig, Printer, ProjectItem, UploadedFile
from . import filament_matching, filament_tuple as ft
from .library_scanner import is_presliced_file

logger = logging.getLogger(__name__)

FIELD = "print_snapshot"
_TUPLE_KEYS = ("manufacturer", "type", "subtype", "color")


def _tuple_dict(t: ft.FilamentTuple) -> dict[str, str | None]:
    return {"manufacturer": t.manufacturer, "type": t.type, "subtype": t.subtype, "color": t.color}


def build(job: Job, config: JobPrinterConfig | None, printer: Printer | None, process_profile: str,
          item_asks: dict[str, dict[str, str | None]] | None = None) -> dict[str, Any]:
    """`process_profile`: what the slice resolved to (`queue_engine.effective_process_profile`, "" for pre-sliced files).
    `item_asks`: project item id -> its filament ask at print time."""
    loaded = list((printer.loaded_filaments if printer else None) or [])
    filaments: list[dict[str, Any]] = []
    for use in filament_matching.plan_for(config, loaded):
        if not 0 <= use.slot < len(loaded):
            continue
        filaments.append({"model_filament": use.model_filament, "slot": use.slot, **_tuple_dict(ft.slot_tuple(loaded[use.slot]))})
    return {
        "printer_id": printer.id if printer else None,
        "printer_name": printer.name if printer else None,
        "model_uuid": printer.model_uuid if printer else None,
        "process_profile": process_profile,
        "job_overrides": job.overrides or None,
        "config_overrides": (config.overrides if config is not None else None) or None,
        "filament_map": (config.filament_map if config is not None else None) or None,
        "filament_profile": (config.filament_profile if config is not None else None) or None,
        "filaments": filaments,
        "item_asks": item_asks or {},
    }


async def capture(session: AsyncSession, job: Job, printer: Printer | None) -> dict[str, Any] | None:
    """The snapshot of `job` starting on `printer`, or None when it cannot be built (logged; the print start goes on without it)."""
    from .queue_engine import effective_process_profile      # the queue engine imports the module that calls this
    try:
        config = None
        if printer is not None:
            config = (await session.execute(select(JobPrinterConfig).where(
                JobPrinterConfig.job_id == job.id, JobPrinterConfig.printer_id == printer.id))).scalars().first()
        source = await session.get(UploadedFile, job.uploaded_file_id) if job.uploaded_file_id is not None else None
        profile = "" if is_presliced_file(source) else effective_process_profile(config, printer)
        asks: dict[str, dict[str, str | None]] = {}
        ids = [int(k) for k in _quantities(job)]
        if ids:
            for item in (await session.execute(select(ProjectItem).where(ProjectItem.id.in_(ids)))).scalars():
                asks[str(item.id)] = _tuple_dict(ft.FilamentTuple.of(
                    item.ask_manufacturer, item.ask_type, item.ask_subtype, item.ask_color))
        return build(job, config, printer, profile, asks)
    except Exception:                                          # a reprint aid must never block the print-start bookkeeping
        logger.exception("Could not build the print snapshot of job %s", job.id)
        return None


def _quantities(job: Job) -> dict[str, Any]:
    try:
        raw = json.loads(job.project_item_quantities or "{}")
    except (TypeError, ValueError):
        return {}
    return {k: v for k, v in raw.items() if str(k).isdigit()} if isinstance(raw, dict) else {}


def filament_of(entry: dict[str, Any]) -> ft.FilamentTuple:
    return ft.FilamentTuple.of(*(entry.get(k) for k in _TUPLE_KEYS))


def item_filament(snapshot: dict[str, Any] | None, item_id: int) -> ft.FilamentTuple | None:
    """The printed filament that was item `item_id`'s own. One filament on the plate: that one. Several: the one that satisfies the
    item's ask *as it was when it printed* (an edit made since cannot move it to another colour). None when nothing was recorded,
    or the item's ask at print time does not single out one printed filament."""
    if not snapshot:
        return None
    used = [filament_of(e) for e in snapshot.get("filaments") or [] if isinstance(e, dict)]
    distinct = {_key(t): t for t in used if not t.is_undefined()}
    if len(distinct) == 1:
        found = next(iter(distinct.values()))
    else:
        recorded = (snapshot.get("item_asks") or {}).get(str(item_id))
        if not isinstance(recorded, dict):
            return None
        ask = filament_of(recorded)
        matches = [t for t in distinct.values() if ft.satisfies(ask, t)]
        if len(matches) != 1:
            return None
        found = matches[0]
    if found.type and not found.subtype:          # a slot reporting no subtype: plain filament, so the ask stays valid
        found = ft.FilamentTuple(found.manufacturer, found.type, ft.STANDARD, found.color)
    return found


def _key(t: ft.FilamentTuple) -> tuple[str | None, ...]:
    return (ft.norm_name(t.manufacturer), ft.norm_name(t.type), ft.norm_name(t.subtype), ft.norm_color(t.color))
