"""Set a printer's filament slots to the inventory spools bound to them (BIZ-453), for plugins with `slot_filament_write`.

Only a spool a person binds is sent, never a slot's own typed values: a client saves its whole slot list, so an old value in it looks
the same as an edit. Nothing here stores anything; the caller refreshes the topology, so a slot always shows what the printer reports."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from ..ids import PrinterId
from ..models import Printer
from ..plugins.capabilities.filament_inventory import InvSpool
from . import filament_matching, print_start
from .abstract_printer_client import AbstractPrinterClient, SlotFilament, SlotFilamentError
from .inventory import read, refs

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SlotWrite:
    slot: int                       # index in `loaded_filaments`
    error: str | None = None        # None = the printer confirmed it


def _client(printer_id: PrinterId) -> AbstractPrinterClient | None:
    from .printer_manager import printer_manager
    try:
        return printer_manager.get_client(printer_id)
    except (KeyError, ValueError):
        return None


def writable(printer: Printer) -> bool:
    client = _client(printer.id)
    return client is not None and client.get_capabilities().slot_filament_write is True


def _position(printer: Printer, slot: dict[str, Any]) -> dict[str, Any] | None:
    """The slot's position in the last topology the printer gave, which a client's edit never touches."""
    key = str(slot.get("position_id", slot.get("slot")))
    return next((p for p in (printer.topology or {}).get("positions", []) if p["id"] == key), None)


def bindings(printer: Printer | None) -> dict[str, str | None]:
    """`{position id: bound spool ref}`, to tell later which slots an edit bound anew."""
    return {str(s.get("position_id", s.get("slot"))): refs.slot_spool_ref(s) for s in (printer.loaded_filaments if printer else None) or []}


def newly_bound(printer: Printer, before: dict[str, str | None]) -> list[int]:
    now = bindings(printer)
    return [i for i, key in enumerate(now) if now[key] is not None and now[key] != before.get(key)]


def _differs(position: dict[str, Any], slot: dict[str, Any], spool: InvSpool) -> bool:
    """Whether the printer's own report of this position disagrees with the spool (an undescribed slot does)."""
    if not position.get("filament"):
        return True
    color = spool.material.color_hex if spool.material else None
    reported = refs.with_spool_color({**position["filament"], "reported": True, "inventory": refs.slot_inventory(slot),
                                      refs.LEGACY_SLOT_KEY: slot.get(refs.LEGACY_SLOT_KEY)}, {spool.ref: color})
    return bool(filament_matching.conflicting_slots([reported], {spool.ref: spool}))


async def send(printer: Printer, indexes: list[int], *, force: bool = False) -> list[SlotWrite]:
    """Set these slots on the printer to their bound spools; one result per slot that needed it (`force`: every slot). Never raises for
    a printer that is offline, busy or refuses. Holds the printer's start lock, so a slot can't change under a print being started."""
    client = _client(printer.id)
    if not indexes or client is None or client.get_capabilities().slot_filament_write is not True:
        return []
    spools = {s.ref: s for s in await read.spools() or []}
    todo: list[tuple[int, str, InvSpool]] = []
    out: list[SlotWrite] = []
    slots = printer.loaded_filaments or []
    for i in indexes:
        spool = spools.get(refs.slot_spool_ref(slots[i]) or "")
        position = _position(printer, slots[i])
        if spool is None:
            out.append(SlotWrite(i, "Themis can't read this spool from the inventory right now."))
        elif position is None or not position.get("reported"):
            out += [SlotWrite(i, "The printer does not report this slot.")] if force else []
        elif force or _differs(position, slots[i], spool):
            todo.append((i, position["id"], spool))
    if not todo:
        return out
    lock = print_start.lock_for(printer.id)
    if lock.locked():
        return out + [SlotWrite(i, "Themis is starting a print on this printer. Try again when it is done.") for i, _, _ in todo]
    async with lock:
        for i, position_id, spool in todo:
            out.append(SlotWrite(i, await _set(client, printer.id, position_id, spool)))
    return sorted(out, key=lambda w: w.slot)


async def _set(client: AbstractPrinterClient, printer_id: PrinterId, position_id: str, spool: InvSpool) -> str | None:
    m = spool.material
    if m is None or not m.material:
        return "This spool has no filament type in the inventory."
    try:
        await asyncio.to_thread(client.set_slot_filament, position_id, SlotFilament(m.material, m.subtype, m.color_hex, m.nozzle_temp_c))
    except SlotFilamentError as e:
        return str(e)
    except Exception:
        logger.exception("Could not set slot %s of printer %s", position_id, printer_id)
        return "Setting the slot failed. The Themis log has the details."
    return None
