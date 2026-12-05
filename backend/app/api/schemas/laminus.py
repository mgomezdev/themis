"""Responses of `/api/v1/laminus` (type-safety R8).

The catalog itself (`GET /laminus/catalog`) is served as pre-serialized bytes and is not modelled. The sidecar may be unconfigured or
unreachable: `status` then reports `laminus_configured: false` / `status: "offline"` with `laminus` null, and the sync routes answer
503 / 502 through `HTTPException` (no body model). A sync either commits at once (`ok`) or parks behind a remap (`pending_remaps`)."""
from __future__ import annotations

from typing import Literal

from pydantic import JsonValue

from .common import ApiModel, Number
from .literals import CatalogState, JobRemapKind, PrinterRemapKind
from ...ids import PrinterId


class LaminusHealthOut(ApiModel):
    """Values passed through from the sidecar's health response, so their shape is the sidecar's: `profile_count` is a
    per-kind object (`{machine, process, filament}`) on current sidecars. Typed loosely so a sidecar change can't 500 the
    status route (e2e caught `profile_count` declared as `int`)."""
    catalog_loaded: JsonValue
    catalog_building: JsonValue
    profile_count: JsonValue


class CatalogCountsOut(ApiModel):
    machine: int
    process: int
    filament: int


class CatalogStatusOut(ApiModel):
    cached: bool
    cached_bytes: int
    fetched_at: Number | None
    laminus_configured: bool
    laminus: LaminusHealthOut | None
    catalog_counts: CatalogCountsOut | None
    status: CatalogState


class CatalogSyncedOut(ApiModel):
    status: Literal["ok"]
    bytes: int


class PendingPrinterRemapOut(ApiModel):
    field: str
    stale_value: str
    options_kind: PrinterRemapKind
    required: bool
    affected_printer_ids: list[PrinterId]
    affected_printer_names: list[str]
    affected_slots: list[int | None]
    affected_model_names: list[str] | None = None     # only a model-mapping entry for a model no printer uses yet


class PendingJobRemapOut(ApiModel):
    field: str
    stale_value: str
    options_kind: JobRemapKind
    required: bool
    affected_config_ids: list[int]
    affected_file_names: list[str]


class PendingInventoryRemapOut(ApiModel):
    printer_preset: str
    stale_name: str
    required: bool
    affected_filament_ids: list[int | str]
    affected_filament_names: list[str]


class PendingRemapsOut(ApiModel):
    printers: list[PendingPrinterRemapOut]
    jobs: list[PendingJobRemapOut]
    inventory_filaments: list[PendingInventoryRemapOut]


class RemapOptionsOut(ApiModel):
    machine: list[str]
    process: list[str]
    filament: list[str]


class CatalogPendingOut(ApiModel):
    status: Literal["pending_remaps"]
    sync_id: str
    pending: PendingRemapsOut
    options: RemapOptionsOut
    inventory_error: str | None


class RemapAppliedOut(ApiModel):
    printers: int
    jobs: int
    inventory_filaments: int


class RemapConfirmedOut(ApiModel):
    status: Literal["ok"]
    applied: RemapAppliedOut
    inventory_failures: list[str]
