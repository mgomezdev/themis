"""What a job printed with, saved when it starts printing, so the order can be reprinted exactly later.

`build` reads the printer, the job and the job's config for that printer at print start and returns a neutral dict (no vendor or
plugin names): the printer and its model, the process profile the slice resolved to, the overrides, and the filament tuple of each
slot that fed the print. `mark_printing` stores it as the job detail `print_snapshot` (origin `core`) in the same transaction as
`status=printing`. `item_filament` answers, for one project item on that plate, which printed filament was its own."""
from __future__ import annotations

from typing import Any

from ..models import Job, JobPrinterConfig, Printer
from . import filament_matching, filament_tuple as ft

FIELD = "print_snapshot"
_TUPLE_KEYS = ("manufacturer", "type", "subtype", "color")


def build(job: Job, config: JobPrinterConfig | None, printer: Printer | None, process_profile: str) -> dict[str, Any]:
    """`process_profile`: what the slice resolved to (`queue_engine.effective_process_profile`)."""
    loaded = list((printer.loaded_filaments if printer else None) or [])
    filaments: list[dict[str, Any]] = []
    for use in filament_matching.plan_for(config, loaded):
        if not 0 <= use.slot < len(loaded):
            continue
        t = ft.slot_tuple(loaded[use.slot])
        filaments.append({"model_filament": use.model_filament, "slot": use.slot, "manufacturer": t.manufacturer,
                          "type": t.type, "subtype": t.subtype, "color": t.color})
    return {
        "printer_id": printer.id if printer else None,
        "printer_name": printer.name if printer else None,
        "model_uuid": printer.model_uuid if printer else None,
        "process_profile": process_profile,
        "job_overrides": job.overrides or None,
        "config_overrides": (config.overrides if config is not None else None) or None,
        "filaments": filaments,
    }


def filament_of(entry: dict[str, Any]) -> ft.FilamentTuple:
    return ft.FilamentTuple.of(*(entry.get(k) for k in _TUPLE_KEYS))


def item_filament(snapshot: dict[str, Any] | None, ask: ft.FilamentTuple) -> ft.FilamentTuple | None:
    """The printed filament that was this item's: the one used slot whose tuple satisfies the item's ask (several slots holding the
    same filament count as one). None when nothing was recorded, no slot satisfies the ask, or two different filaments do (a
    multi-colour plate the ask cannot tell apart)."""
    if not snapshot:
        return None
    used = [filament_of(e) for e in snapshot.get("filaments") or [] if isinstance(e, dict)]
    used = [t for t in used if not t.is_undefined()]
    matches = {_key(t): t for t in used if ft.satisfies(ask, t)}
    if len(matches) != 1:
        return None
    found = next(iter(matches.values()))
    if found.type and not found.subtype:          # a slot reporting no subtype: plain filament, so the ask stays valid
        found = ft.FilamentTuple(found.manufacturer, found.type, ft.STANDARD, found.color)
    return found


def _key(t: ft.FilamentTuple) -> tuple[str | None, ...]:
    return (ft.norm_name(t.manufacturer), ft.norm_name(t.type), ft.norm_name(t.subtype), ft.norm_color(t.color))
