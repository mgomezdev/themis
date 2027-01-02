"""Responses of `/api/v1/printers` (printers.py, printer_plate.py, printer_topology.py)."""
from __future__ import annotations

from pydantic import JsonValue

from ...services.providers.contract import ArtifactKind
from .common import ApiModel, JsonObject, Number
from .literals import AssumedResult, MachineSource
from ...ids import JobId, PrinterId, ProjectItemId


class PrinterOut(ApiModel):
    id: PrinterId
    name: str
    printer_type: str
    topology: JsonObject | None
    topology_revision: int
    topology_error: str | None
    plugin_id: str | None
    manufacturer_id: str | None
    model_id: str | None
    model_uuid: str | None
    connection_config: JsonObject              # without credentials
    secrets_set: list[str]                     # names of the `connection_config` credentials that are saved
    awaiting_plate_clear: bool
    orca_printer_profiles: list[JsonValue]
    machine_profile_override: str | None
    nozzle_variant: JsonObject | None
    machine_profile: str | None
    machine_profile_reason: str | None
    model_slicer_plugin_id: str | None
    brand_slicer_plugin_id: str | None
    print_artifact_kind: ArtifactKind
    slicer_plugin_id: str | None
    model_label: str | None
    enabled: bool
    queue_on: bool
    queue_paused_reason: str | None
    configured: bool
    config_error: str | None
    loaded_filaments: list[JsonValue]
    build_plate_type: str | None
    no_snapshots_while_idle: bool
    bed_x_mm: Number
    bed_y_mm: Number
    bed_z_mm: Number | None
    schedule_id: int | None        # BIZ-403: the availability schedule switching its queue on/off (None = always available)
    schedule_paused: bool          # a person switched the queue off: schedule events are ignored until resumed
    machine_rate_per_hour: Number | None
    preferred_slicer_plugin_id: str | None
    slice_overrides: JsonObject
    default_process_profile: str | None
    single_colour_only: bool
    waiver_flag_at: int
    waiver_stop_at: int
    test_print_job_id: JobId | None
    heat_watts: int | None = None          # BIZ-412: heat-up draw estimate (None = the default estimate)
    power_circuit: str | None = None       # BIZ-412: the power budget applies per circuit (None = the default circuit)
    pinned_slicer_version: str | None = None   # BIZ-416: always slice with this engine release (None = the provider's default)
    connected: bool


class PrinterTypeOut(ApiModel):
    """A model a plugin declares, plus the registry's stable id for it."""
    plugin_id: str
    manufacturer_id: str
    manufacturer_name: str
    model_id: str
    display_name: str
    bed_mm: list[Number]
    toolheads: int
    custom: bool
    connection_fields: list[JsonObject]
    plugin_enabled: bool
    model_uuid: str | None
    model_enabled: bool


class PrinterFileOut(ApiModel):
    id: str
    name: str
    size: int
    modified_at: str | None
    is_dir: bool
    metadata: JsonObject | None
    printable: bool


class PrinterFilesEntry(ApiModel):
    printer_id: PrinterId
    printer_name: str
    files: list[PrinterFileOut]
    error: str | None
    can_delete: bool
    can_download: bool


class AllPrinterFilesOut(ApiModel):
    printers: list[PrinterFilesEntry]


class OrcaMachineOut(ApiModel):
    name: str
    vendor: str
    printer_model: str
    nozzle: str
    source: MachineSource
    uuid: str


class RescanOut(ApiModel):
    machine_presets: int


class DiscoveredAdded(ApiModel):
    printer_id: PrinterId
    name: str
    configured: bool
    config_error: str | None


class DiscoveredInUse(ApiModel):
    printer_id: PrinterId
    name: str
    model: str | None


class DiscoveredPrinterOut(ApiModel):
    model_uuid: str | None
    printer_type: str
    plugin_id: str | None
    display_name: str
    ip: str
    model: str | None
    name: str | None
    serial: str | None
    connection_config: JsonObject
    note: str | None
    already_added: bool
    added_printer: DiscoveredAdded | None
    ip_in_use_by: DiscoveredInUse | None


class DiscoverOut(ApiModel):
    ranges: list[str]
    scanned: int
    truncated: bool
    found: list[DiscoveredPrinterOut]


class TestConnectionOut(ApiModel):
    """`error` is absent on success (serve with `response_model_exclude_unset=True`)."""
    ok: bool
    error: str | None = None


class SavedPrinterTestOut(ApiModel):
    ok: bool
    error: str | None
    configured: bool
    config_error: str | None


class PrinterProfilesOut(ApiModel):
    print_profiles: list[str]
    filament_profiles: list[str]


class SlotConflictsOut(ApiModel):
    conflicts: list[int]
    undescribed: list[int]     # bound slots the printer has no filament set for (only when `writable`)
    writable: bool             # Themis can set this printer's slots to the bound spools (`POST .../slots/{index}/set-on-printer`)


class SlotWriteOut(ApiModel):
    """What came of setting one slot on the printer: `error` is null when the printer confirmed it."""
    slot: int
    error: str | None


class PrinterUpdateOut(PrinterOut):
    slot_writes: list[SlotWriteOut]     # the slots a newly bound spool was sent to (empty when none needed it)


class WaiverOut(ApiModel):
    id: int
    part_key: str
    file_name: str | None
    failures: int
    last_failure_at: str | None
    projects: list[str]


class TestPrintOut(ApiModel):
    job_id: JobId


class PlatePart(ApiModel):
    project_item_id: ProjectItemId
    file_name: str
    quantity: int


class HeldPart(ApiModel):
    project_item_id: ProjectItemId
    quantity: int


class AssumedPlate(ApiModel):
    """A plate cleared without a report; `requeued_job_ids`/`held`/`requeue_errors` appear only when the repack produced them."""
    job_id: JobId
    result: AssumedResult
    requeued_job_ids: list[JobId] | None = None
    held: list[HeldPart] | None = None
    requeue_errors: list[str] | None = None


class PlateClearedOut(ApiModel):
    """Serve with `response_model_exclude_unset=True`: each outcome key is present only when that step produced it."""
    ok: bool
    requeued_job_ids: list[JobId] | None = None
    held: list[HeldPart] | None = None
    requeue_errors: list[str] | None = None
    assumed: list[AssumedPlate] | None = None


class TopologyRefreshOut(ApiModel):
    topology: JsonObject
    revision: int
