"""Responses of `/api/v1/inventory` (type-safety R7).

Materials and spools mirror the neutral `InvMaterial` / `InvSpool` capability DTOs (minus the provider-private `raw`), and no provider
code is imported: the shape is the capability's, whichever provider fills it. A provider decides which optional fields it populates
(one provider's spool has no `url`; another's material carries `profile_links`; a cached row written by an older build may lack keys), and
may hand back values the dataclass hints do not promise, so everything but `ref` is optional and the routes serve these with
`response_model_exclude_unset=True`: a key the provider did not report stays absent rather than becoming `null`. Numbers use `Number`
(a provider may report `1000` or `1000.0`)."""
from __future__ import annotations

from pydantic import JsonValue

from .common import ApiModel, Number, OpenModel
from .literals import PendingWriteSource, PendingWriteStatus
from ...ids import JobId, PrinterId


class InvMaterialOut(OpenModel):
    ref: str
    name: str | None = None
    material: str | None = None
    subtype: str | None = None
    color_hex: str | None = None
    vendor: str | None = None
    density: Number | None = None
    diameter: Number | None = None
    nozzle_temp_c: int | None = None
    profile_links: dict[str, list[str]] | None = None
    archived: bool = False


class InvSpoolOut(OpenModel):
    ref: str
    material_ref: str | None = None
    material: InvMaterialOut | None = None
    remaining_g: Number | None = None
    initial_g: Number | None = None
    location: str | None = None
    label: str | None = None
    archived: bool = False
    lot: str | None = None     # manufacturer lot / batch number, when the provider keeps one (BIZ-423)
    url: str | None = None


class InvSpoolListItemOut(InvSpoolOut):
    """A listed spool: `unsynced` is true while a queued weight write overrides what the provider reported."""
    unsynced: bool = False


class MaterialsOut(ApiModel):
    """`provider` is the active provider id; `stale`/`as_of`: answered from the last-known cache when it is unreachable."""
    provider: str
    stale: bool
    as_of: str
    items: list[InvMaterialOut]


class SpoolsOut(ApiModel):
    provider: str
    stale: bool
    as_of: str
    items: list[InvSpoolListItemOut]


class SyncNowOut(ApiModel):
    material_count: int
    spool_count: int


class SyncStatusOut(ApiModel):
    """Never fails: with no provider selected `provider` is null, `capabilities` empty and the health fields are defaults.
    `max_disconnect_minutes` is a plugin setting (any JSON the user saved), so it is not narrowed."""
    provider: str | None
    capabilities: list[str]
    enabled: bool
    interval_minutes: int
    last_sync_at: str | None
    last_attempt_at: str | None
    last_error: str | None
    last_error_code: str | None
    disconnected_since: str | None
    max_disconnect_minutes: JsonValue | None
    disconnect_alerted: bool
    pending_count: int
    cache_as_of: str | None


class SuspendedSpoolOut(ApiModel):
    spool_ref: str
    reason: str
    since: str
    job_id: JobId | None


class TrackingOut(ApiModel):
    provider: str | None
    items: list[SuspendedSpoolOut]


class ResumeTrackingOut(ApiModel):
    provider: str
    spool_ref: str
    tracking: str


class PendingWriteOut(ApiModel):
    id: int
    provider: str
    spool_ref: str
    target_g: Number
    job_id: JobId | None
    printer_id: PrinterId | None
    source: PendingWriteSource
    created_at: str
    attempts: int
    last_attempt_at: str | None
    last_error: str | None
    status: PendingWriteStatus
    pre_weight_g: Number | None
    conflict_current_g: Number | None


class PendingWritesOut(ApiModel):
    provider: str | None
    items: list[PendingWriteOut]


class FlushedOut(ApiModel):
    applied: int


class ResolvedLabelOut(ApiModel):
    spool_ref: str | None
    material_ref: str | None        # set only when the text names a material (filament) rather than a spool


class InvTagOut(ApiModel):
    uid: str                        # normalised: upper-case hex, no separators
    spool_ref: str | None           # null: the tag is not linked to a spool


class LowStockOut(ApiModel):
    default_g: Number | None
    overrides: dict[str, Number]


class InventorySettingsOut(ApiModel):
    provider: str | None
    deduct_on_complete: bool
    low_stock: LowStockOut
