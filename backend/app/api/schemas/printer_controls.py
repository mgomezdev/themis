"""Responses of the live printer controls, the printer's own file storage and the camera load stats
(printer_controls.py, printer_files.py, cameras.py)."""
from __future__ import annotations

from .common import ApiModel, Number
from .printers import PrinterFileOut
from ...ids import PrinterId


class OkOut(ApiModel):
    ok: bool


class PrinterUploadOut(ApiModel):
    ok: bool
    filename: str
    started: bool


class StoredFilePrintOut(ApiModel):
    ok: bool
    file_id: str
    started: bool


class PrinterFileListOut(ApiModel):
    printer_id: PrinterId
    directory: str
    files: list[PrinterFileOut]
    can_delete: bool
    can_download: bool


class CameraStreamStats(ApiModel):
    printer_id: PrinterId
    viewers: int
    frames: int
    bytes_in: int
    bytes_out: int
    uptime_s: Number


class CameraStatsOut(ApiModel):
    streams: list[CameraStreamStats]
    viewers: int
    max_streams: int
    snapshot_hits: int
    snapshot_grabs: int
