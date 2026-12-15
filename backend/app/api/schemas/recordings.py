"""Responses of the printer recordings routes (printer_recordings.py)."""
from __future__ import annotations

from typing import Literal

from .common import ApiModel
from ...ids import PrinterId

RecordingStatus = Literal["ready", "processing", "failed"]


class PrinterRecordingOut(ApiModel):
    id: str
    name: str
    size: int | None
    created_at: str | None
    status: RecordingStatus
    has_thumbnail: bool
    print_name: str | None
    print_seconds: int | None


class PrinterRecordingsEntry(ApiModel):
    """One printer's recordings. `error` = couldn't look (offline, timed out, protocol error); `unavailable` = the printer
    answered but has nothing to serve in its current setup (e.g. no timelapse storage) — a note, not a failure."""
    printer_id: PrinterId
    printer_name: str
    recordings: list[PrinterRecordingOut]
    error: str | None
    unavailable: str | None
    can_delete: bool


class AllPrinterRecordingsOut(ApiModel):
    printers: list[PrinterRecordingsEntry]
