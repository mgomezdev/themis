"""Printer holds: reasons a printer claims no new queue work while its queue switch stays on (BIZ-413, BIZ-414).

Two kinds of source:

* derived — answered from its own state each time, so ending the cause ends the hold with nothing to reset:
  maintenance (`maintenance_service.holds`): a `can_hold` item overdue past its threshold and not snoozed.
* stored — `printers.hold_kind` / `hold_reason`, placed by Themis when something happened that a person should look at, and
  kept until a person resumes the printer (`release`):
    - `external`: a print Themis didn't send (touchscreen, vendor app, Mainsail ...). Detected from the neutral live state —
      the printer reports a print while no Themis job is uploading/printing on it — so no plugin needs to name it. Also
      engages the plate gate, so plate-cleared ends it.
    - `alarm`: an alarm at or above `queue_config.hold_alarm_severity`.
    - `halt`: the printer halted a Themis print (filament runout, a fault) and `hold_on_print_halt` is on.
    - `offline`: offline for `hold_offline_minutes`.
  The first hold placed wins; a later cause doesn't overwrite it (one resume clears it).

The queue engine asks once per cycle and again before an upload; Fleet and the dispatch explainer show the same answer.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..ids import PrinterId
from ..models import Job, Printer, QueueConfig
from . import maintenance_service

logger = logging.getLogger("app")

KINDS = ("external", "alarm", "halt", "offline")
EXTERNAL_REASON = "In use outside Themis"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def reasons(session: AsyncSession, printers: list[Printer]) -> dict[PrinterId, list[str]]:
    """Printer id → why it is held (absent = not held). A stored hold comes first."""
    out: dict[PrinterId, list[str]] = {}
    for p in printers:
        if p.hold_kind:
            out.setdefault(p.id, []).append(p.hold_reason or p.hold_kind)
    for pid, reason in (await maintenance_service.holds(session, printers)).items():
        out.setdefault(pid, []).append(reason)
    return out


async def config(session: AsyncSession) -> QueueConfig | None:
    return await session.get(QueueConfig, 1)


async def place(session: AsyncSession, printer_id: PrinterId, kind: str, reason: str) -> bool:
    """Hold the printer unless it is already held. True = newly held (the caller commits, then announces). An `external` hold
    also engages the plate gate in the DB row (the caller mirrors it in the printer manager)."""
    assert kind in KINDS, kind
    values: dict = {"hold_kind": kind, "hold_reason": reason[:255], "hold_at": _now()}
    if kind == "external":
        values["awaiting_plate_clear"] = True
    result = await session.execute(update(Printer).where(Printer.id == printer_id, Printer.hold_kind.is_(None)).values(**values))
    return bool(getattr(result, "rowcount", 0))


async def release(session: AsyncSession, printer_id: PrinterId, kinds: tuple[str, ...] | None = None) -> bool:
    """End a stored hold (all kinds, or only `kinds`). True = one was ended. The caller commits and wakes the queue."""
    stmt = update(Printer).where(Printer.id == printer_id, Printer.hold_kind.is_not(None))
    if kinds is not None:
        stmt = stmt.where(Printer.hold_kind.in_(kinds))
    result = await session.execute(stmt.values(hold_kind=None, hold_reason=None, hold_at=None))
    return bool(getattr(result, "rowcount", 0))


def is_printing_state(state: object) -> bool:
    """The neutral live state of a printer that is running a print (paused included)."""
    from ..enums import PrinterState
    return state in (PrinterState.RUNNING, PrinterState.PAUSE)


async def has_themis_print(session: AsyncSession, printer_id: PrinterId) -> bool:
    """A Themis job is being sent to, or printing on, this printer. Themis sets the plate gate before it sends a start, and a
    job stays `uploading` until the printer reports the print, so a print in flight is always one of these."""
    return (await session.execute(select(Job.id).where(
        Job.assigned_printer_id == printer_id,
        Job.status.in_([JobStatus.UPLOADING, JobStatus.PRINTING, JobStatus.PAUSED])).limit(1))).first() is not None


async def announce(printer_name: str, printer_id: PrinterId, reason: str) -> None:
    """Best-effort notification for a newly placed hold (the `printer.paused` channel event). Never raises."""
    try:
        from .notify import notify
        await notify("printer.paused", None, f"{printer_name} on hold",
                     f"{printer_name}: {reason}. It takes no queue work until you resume it (Fleet).",
                     message_id=f"printer.held:{printer_id}:{_now()}")
    except Exception:                                   # noqa: BLE001
        logger.exception("Could not announce the hold on printer %s", printer_id)
