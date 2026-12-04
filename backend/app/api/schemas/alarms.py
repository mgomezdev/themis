"""Responses of `/api/v1/alarms` (type-safety R9)."""
from __future__ import annotations

from .common import ApiModel
from .literals import Severity
from ...ids import PrinterId


class AlarmOut(ApiModel):
    id: int
    printer_id: PrinterId
    printer_name: str | None
    code: str
    severity: Severity
    message: str
    source: str | None
    help_url: str | None
    first_seen: str
    last_seen: str
    resolved_at: str | None
    acknowledged_at: str | None
    active: bool


class AlarmPrinterSummaryOut(ApiModel):
    printer_id: PrinterId
    count: int
    worst: Severity


class AlarmSummaryOut(ApiModel):
    count: int
    worst: Severity | None
    printers: list[AlarmPrinterSummaryOut]


class AlarmSettingsOut(ApiModel):
    min_severity: Severity
    severities: list[Severity]


class AcknowledgedAllOut(ApiModel):
    acknowledged: int
