"""Responses of `/api/v1/maintenance` (type-safety R9)."""
from __future__ import annotations

from .common import ApiModel, Number
from .literals import CalendarUnit, MaintenanceScope, TriggerType
from ...ids import PrinterId


class TriggerOut(ApiModel):
    id: int
    trigger_type: TriggerType
    amount: Number
    unit: CalendarUnit | None
    hold_after: Number | None = None


class MaintenanceItemOut(ApiModel):
    id: int
    name: str
    scope: MaintenanceScope
    machine_vendor: str | None
    machine_model: str | None
    enabled: bool
    notes: str | None
    can_hold: bool
    triggers: list[TriggerOut]


class TemplateTriggerOut(ApiModel):
    trigger_type: TriggerType
    amount: Number
    unit: CalendarUnit | None


class MaintenanceTemplateOut(ApiModel):
    name: str
    description: str
    triggers: list[TemplateTriggerOut]


class DueStatusOut(ApiModel):
    printer_id: PrinterId
    printer_name: str
    item_id: int
    item_name: str
    due: bool
    last_done_at: str
    can_hold: bool
    overdue: str | None            # the most overdue trigger in words ("3 jobs past due"); None when not due
    held: bool                     # the item holds the printer's queue now (escalated and not snoozed)
    hold_reason: str | None        # set once escalated past the hold threshold, snoozed or not
    snoozed_until: str | None


class MaintenanceDoneOut(ApiModel):
    printer_id: PrinterId
    item_id: int
    last_done_at: str


class MaintenanceSnoozeOut(ApiModel):
    printer_id: PrinterId
    item_id: int
    snoozed_until: str | None


class MaintenanceHistoryOut(ApiModel):
    id: int
    printer_id: PrinterId
    item_id: int
    item_name: str
    done_at: str
    note: str | None
    print_hours: Number
    job_count: int
