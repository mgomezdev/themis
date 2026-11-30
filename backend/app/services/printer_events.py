"""Typed printer events published by the printer clients' callbacks (BIZ-251)."""
from __future__ import annotations

from typing import Any

from .events import Event
from ..ids import PrinterId


class PrintCompleted(Event):
    printer_id: PrinterId
    state: Any


class PrinterStateChanged(Event):
    printer_id: PrinterId
    state: Any


class FilamentsChanged(Event):
    printer_id: PrinterId
    slots: list


class AlarmsReported(Event):
    """The printer's current problems (neutral `Alarm`s, already translated from the vendor's codes by its plugin)."""
    printer_id: PrinterId
    alarms: list
