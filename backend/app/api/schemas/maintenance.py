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


class MaintenanceItemOut(ApiModel):
    id: int
    name: str
    scope: MaintenanceScope
    machine_vendor: str | None
    machine_model: str | None
    enabled: bool
    notes: str | None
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


class MaintenanceDoneOut(ApiModel):
    printer_id: PrinterId
    item_id: int
    last_done_at: str
