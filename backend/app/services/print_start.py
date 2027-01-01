"""Serialize hardware start with operator clearance and queue permission changes."""

from __future__ import annotations

import asyncio
from concurrent.futures import Executor
from typing import TYPE_CHECKING, TypeVar
from weakref import WeakValueDictionary

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import rows_affected
from ..models import Printer
from ..ids import PrinterId

if TYPE_CHECKING:
    from .abstract_printer_client import AbstractPrinterClient, StartPrintOptions
    from .printer_manager import PrinterManager

T = TypeVar("T")

_locks: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, int], asyncio.Lock] = WeakValueDictionary()


def lock_for(printer_id: PrinterId) -> asyncio.Lock:
    return _locks.setdefault((asyncio.get_running_loop(), printer_id), asyncio.Lock())


async def reserve_plate(session: AsyncSession, manager: PrinterManager, printer_id: PrinterId, *, queued: bool) -> bool:
    """Persist the gate before submission. The caller holds the printer's start lock."""
    if manager.is_awaiting_plate_clear(printer_id):
        return False
    claim = update(Printer).where(Printer.id == printer_id, Printer.awaiting_plate_clear.is_(False))
    if queued:
        claim = claim.where(Printer.queue_on.is_(True))
    result = await session.execute(claim.values(awaiting_plate_clear=True))
    if not rows_affected(result):
        return False
    await session.commit()
    manager.set_awaiting_plate_clear(printer_id, True)
    return True


async def release_plate(session: AsyncSession, manager: PrinterManager, printer_id: PrinterId) -> None:
    """Undo `reserve_plate` when the plugin refused the start before sending anything (e.g. an invalid file id). Only for a
    refusal that provably never reached the printer: an unconfirmed start keeps the gate."""
    await session.execute(update(Printer).where(Printer.id == printer_id).values(awaiting_plate_clear=False))
    await session.commit()
    manager.set_awaiting_plate_clear(printer_id, False)


async def send(client: AbstractPrinterClient, filename: str, options: StartPrintOptions | None, *, executor: Executor | None = None) -> bool:
    """Keep the caller's start lock held until the submitted command returns, even on cancellation."""
    return await until_done(asyncio.get_running_loop().run_in_executor(executor, client.start_print, filename, options))


async def until_done(pending: asyncio.Future[T]) -> T:
    """A command already handed to the printer can't be taken back: a cancelled caller, who holds the start lock, still waits for it."""
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        while not pending.done():
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not pending.cancelled():
            pending.exception()
        raise
