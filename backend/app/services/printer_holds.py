"""Printer holds: reasons a printer claims no new queue work while its queue switch stays on (BIZ-413, BIZ-414).

A hold is derived, never stored here: each source answers from its own state, so ending the cause (marking maintenance done,
clearing an error) ends the hold with nothing to reset. The queue engine asks once per cycle; Fleet and the dispatch
explainer show the same answer.

Sources:
* maintenance (`maintenance_service.holds`): a `can_hold` item overdue past its threshold and not snoozed.
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import PrinterId
from ..models import Printer
from . import maintenance_service


async def reasons(session: AsyncSession, printers: list[Printer]) -> dict[PrinterId, list[str]]:
    """Printer id → why it is held (empty / absent = not held)."""
    out: dict[PrinterId, list[str]] = {}
    for pid, reason in (await maintenance_service.holds(session, printers)).items():
        out.setdefault(pid, []).append(reason)
    return out
