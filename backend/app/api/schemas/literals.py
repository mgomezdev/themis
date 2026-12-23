"""Closed value sets that response fields are typed with, so the OpenAPI schema (and the generated frontend types) carry the union
instead of a bare `string`.

Only a set the backend itself enforces belongs here: a constant the code validates input against, a value only Themis code can write,
or one derived by a fixed rule. A field whose values a plugin, a provider or free text can supply stays `str`.
`tests/api/test_response_literals.py` pins each alias to the constant it mirrors."""
from __future__ import annotations

from typing import Literal

from ...plugins.capabilities.definition import Mode as CapabilityMode
from ...plugins.host import CapabilityState
from ...plugins.manifest import ConnectionState, NavPlacement, Renderer, UiMode
from ...services.abstract_printer_client import Severity
from ...services.providers.contract import OverrideKind
from ...services.providers.slicing import Flow

__all__ = [
    "CapabilityState", "ConnectionState", "Renderer", "Severity", "CapabilityMode", "NavPlacement", "UiMode", "Flow",
    "OrderType", "CalendarUnit", "SlicedKind",
    "ProviderState", "InstallStatus", "InstallSource", "PendingChange", "DormantDefaultReason", "ModelDormantReason",
    "ProjectStage", "PaymentStatus", "PaymentMethod", "ItemKind", "PackRule", "ReviewLevel", "ReviewTab",
    "OrderStatus", "CustomerProjectStatus", "CatalogState", "EligibilitySource", "LibraryFileKind", "PartKind", "PartTargetKind",
    "StaleReason", "PrinterRemapKind", "JobRemapKind", "PendingWriteSource", "PendingWriteStatus", "TriggerType",
    "MaintenanceScope", "AssumedResult", "OverrideKind", "MachineSource",
]

# --- plugins / capabilities
ProviderState = Literal["serving", "waiting", "error", "disabled", "none_selected", "no_provider", "dormant", "not_selected"]
"""A plugin's per-capability state: a `CapabilityState`, or `not_selected` for a provider the capability's choice passes over."""
InstallStatus = Literal["pending_restart", "active", "error", "pending_removal"]       # `installed_plugins.status`, written by the installer/loader only
InstallSource = Literal["upload", "github"]                                           # a staged package comes from one of the two
PendingChange = Literal["install", "update", "uninstall"]
DormantDefaultReason = Literal["plugin_removed", "plugin_disabled", "provider_unavailable"]    # a choose-one default that cannot serve
ModelDormantReason = Literal["plugin_removed", "plugin_disabled", "model_removed"]

# --- projects / orders / customers / payments
ProjectStage = Literal["draft", "planning", "queued"]
OrderType = Literal["customer", "internal"]
"""`projects.order_type` / `orders.order_type`: validated on the request bodies, and normalised to `internal` for an out-of-set stored value (v086)."""
PaymentStatus = Literal["unpaid", "partial", "paid"]
PaymentMethod = Literal["cash", "card", "bank_transfer", "check", "other"]
ItemKind = Literal["stl", "3mf_object", "3mf_plate", "gcode"]
PackRule = Literal["split", "together", "solo", "locked"]
ReviewLevel = Literal["error", "note", "ok"]
ReviewTab = Literal["details", "items", "groups"]
OrderStatus = Literal["hold", "queued", "complete", "in_progress"]                   # derived from the order's jobs (`orders._derive`)
CustomerProjectStatus = Literal["pending", "active", "completed"]                    # derived from the project's jobs

# --- files / slicing / catalog
CatalogState = Literal["online", "building", "offline", "unconfigured"]
EligibilitySource = Literal["manual", "target", "equivalent", "backfill"]
LibraryFileKind = Literal["stl", "3mf", "gcode", "gcode_3mf"]
PartKind = Literal["printed", "purchased", "assembly"]
PartTargetKind = Literal["file", "3mf_plate", "3mf_object"]
StaleReason = Literal["presets_changed", "slicer_version_changed"]
PrinterRemapKind = Literal["machine", "filament"]
JobRemapKind = Literal["process", "filament"]
MachineSource = Literal["system", "user"]                  # an Orca machine preset's origin; the catalog route only ever serves `system`
SlicedKind = Literal["gcode", "gcode_3mf"]               # a sliced version's `artifact_kind` (a printable output, never a model)

# --- inventory / maintenance / printers
PendingWriteSource = Literal["queue", "manual_complete"]
PendingWriteStatus = Literal["pending", "conflict", "applied", "superseded", "discarded"]
TriggerType = Literal["calendar", "job_time", "job_count"]
CalendarUnit = Literal["hours", "days", "weeks", "months"]       # `maintenance_triggers.unit`, for a calendar trigger
MaintenanceScope = Literal["general", "model"]
AssumedResult = Literal["assumed_good", "assumed_failed"]
