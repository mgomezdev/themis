"""Responses of `/api/v1/jobs`, `/api/v1/queue`, `/api/v1/job-fields` and `/api/v1/slicer-sends` (jobs.py, job_actions.py, queue.py,
job_fields.py, slicer_sends.py). The job dict is built by `jobs._to_dict`; the list, history, queue and detail shapes extend it."""
from __future__ import annotations

from typing import Literal

from pydantic import Field, JsonValue

from ...enums import EstimateStatus, JobStatus
from .common import ApiModel, JsonObject, Number, OpenModel
from ...services.providers.contract import OverrideKind
from .printers import HeldPart
from ...ids import FileId, GroupId, JobId, OrderId, PrinterId, ProjectId, ProjectItemId, SlicedVersionId


class JobOut(ApiModel):
    """A job as `jobs._to_dict` returns it: every key is always present, a value may be null."""
    id: JobId
    uploaded_file_id: FileId
    plate_number: int
    order_id: OrderId | None
    project_id: ProjectId | None
    assigned_printer_id: PrinterId | None
    queue_position: Number | None
    status: JobStatus
    overrides: JsonObject | None
    min_bed_mm: JsonObject | None
    printer_preference: JsonObject | None
    planned_printer_id: PrinterId | None = None     # BIZ-397: fleet timeline plan
    source_app: str | None
    send_id: str | None
    outcome: str | None
    project_item_quantities: JsonObject | None
    created_at: str
    updated_at: str
    completed_at: str | None
    actual_filament_grams: Number | None
    actual_seconds: Number | None
    actual_filament_breakdown: list[JsonValue] | None
    deduction_skipped: bool | None
    deduction_note: str | None
    estimate_status: EstimateStatus | None
    estimate_seconds: Number | None
    estimate_filament_grams: Number | None
    estimate_filament_breakdown: list[JsonValue] | None
    estimate_preset_label: JsonObject | None
    filament_cost: Number | None
    not_before: str | None
    save_slice: bool
    save_slice_name: str | None
    allow_cached_slice: bool
    sliced_version_id: SlicedVersionId | None
    slice_cache_info: JsonObject | None
    # BIZ-404: the recorded plate closeout ({"objects": {label: {state, project_item_id, skipped}}, "whole_plate_failed",
    # "snapshot", "at"}); `snapshot` true = GET /jobs/{id}/closeout/snapshot serves its plate image.
    plate_closeout: JsonObject | None


class EligiblePrinterOut(ApiModel):
    id: PrinterId
    name: str


class ModelTargetOut(ApiModel):
    """`overrides` is absent (not null) when the target has none: serve with `response_model_exclude_unset=True`."""
    model_uuid: str | None
    model_label: str | None
    print_profile: str
    filament_profile: str | None
    filament_manufacturer: str | None
    filament_type: str | None
    filament_subtype: str | None
    filament_color: str | None
    filament_map: list[JsonValue] | None
    overrides: JsonObject | None = None


class SpoolWarningOut(ApiModel):
    """`inventory.preflight.check_spool_sufficiency`: the spool is short of what the job needs."""
    spool_id: int | str
    spool_ref: str
    spool_label: str
    remaining_g: Number
    needed_g: Number
    message: str


class JobListOut(JobOut):
    """`GET /jobs`: a job plus its materials, eligible printers and make/model targets."""
    materials: list[str]
    eligible_printers: list[EligiblePrinterOut]
    model_targets: list[ModelTargetOut]


class JobHistoryOut(JobOut):
    """`GET /jobs/history`: a job plus the names of its file, printer and project (null when gone)."""
    file_name: str | None
    printer_name: str | None
    project_name: str | None


class JobFileOut(ApiModel):
    id: FileId
    original_filename: str


class JobPlateOut(ApiModel):
    estimated_time: Number | None
    filament_g: Number | None
    thumbnail_path: str | None


class FilamentMatchOut(ApiModel):
    eligible: bool
    slots: list[int]
    reasons: list[str]


class JobPrinterConfigOut(ApiModel):
    """`overrides` is absent (not null) when the config has none: serve with `response_model_exclude_unset=True`."""
    printer_id: PrinterId
    printer_name: str
    printer_type: str
    print_profile: str
    filament_profile: str | None
    filament_manufacturer: str | None
    filament_type: str | None
    filament_subtype: str | None
    filament_color: str | None
    tool_index: int | None
    filament_map: list[JsonValue] | None
    overrides: JsonObject | None = None
    slice_failed: bool
    slice_error: str | None
    filament_match: FilamentMatchOut
    from_model_target: bool
    low_stock_warning: SpoolWarningOut | None


class AssignedPrinterOut(ApiModel):
    id: PrinterId
    name: str
    printer_type: str


class JobDetailsOut(JobOut):
    """`GET /jobs/{id}/details`: the job screen's shape. Serve with `response_model_exclude_unset=True` (nested `overrides`)."""
    block_reason: str | None
    unmatched_filaments: JsonObject
    file: JobFileOut | None
    plate: JobPlateOut | None
    printer_configs: list[JobPrinterConfigOut]
    model_targets: list[ModelTargetOut]
    assigned_printer: AssignedPrinterOut | None
    filament_grams_live: Number | None
    estimated_seconds_live: Number | None


class DetailFieldOut(ApiModel):
    """One job detail field (`job_details.DetailResult`): `status` is ok | unsupported | unavailable | unknown_field."""
    status: str
    value: JsonValue
    origin: str | None
    updated_at: str | None


class JobDetailFieldsOut(ApiModel):
    job_id: JobId
    fields: dict[str, DetailFieldOut]


class OverrideSettingOut(ApiModel):
    key: str
    label: str
    kind: OverrideKind
    options: list[str]


class SettingChangeOut(ApiModel):
    key: str
    from_: str = Field(alias="from")
    to: str


class SlotWarningOut(ApiModel):
    used_slots: int
    printer_slots: int


class SettingTranslationOut(ApiModel):
    """A setting from the uploaded file the slicing provider rewrites before slicing (BIZ-385): `action` rename / map / clamp /
    drop; a drop has null `to_key` / `to`."""
    key: str
    action: Literal["rename", "map", "clamp", "drop"]
    from_: str = Field(alias="from")
    to_key: str | None
    to: str | None


class OverrideCheckOut(ApiModel):
    """`error` is absent unless the check could not run (serve with `response_model_exclude_unset=True`)."""
    has_embedded_settings: bool
    has_findings: bool = Field(description="A setting change or slot warning needs a decision; translations alone don't count")
    setting_changes: list[SettingChangeOut]
    slot_warning: SlotWarningOut | None
    translations: list[SettingTranslationOut] = []   # absent when nothing was rewritten
    error: str | None = None


class VerifySliceOut(ApiModel):
    ok: bool
    error: str | None


class SliceFailureOut(ApiModel):
    printer_id: PrinterId
    print_profile: str
    filament_profile: str | None
    slice_error: str | None


class JobResultsOut(ApiModel):
    """`requeue_errors` is absent unless a repack failed (serve with `response_model_exclude_unset=True`)."""
    ok: bool
    requeued_job_ids: list[JobId]
    held: list[HeldPart]
    requeue_errors: list[str] | None = None


class OutcomeFailureOut(ApiModel):
    project_item_id: ProjectItemId
    quantity_failed: int


class JobOutcomeOut(JobOut):
    failures: list[OutcomeFailureOut]


class JobFieldSourceOut(ApiModel):
    plugin_id: str
    description: str
    type_hint: str
    supported: bool


class JobFieldOut(ApiModel):
    name: str
    sources: list[JobFieldSourceOut]


# --- queue -------------------------------------------------------------------------------------------------------------------------


class QueueJobOut(ApiModel):
    """An active job (`queue._enrich`): fewer job keys than `JobOut` (no `overrides`, actuals or cost), plus its materials, eligible printers and low-stock warning."""
    id: JobId
    uploaded_file_id: FileId
    plate_number: int
    order_id: OrderId | None
    project_id: ProjectId | None
    assigned_printer_id: PrinterId | None
    queue_position: Number | None
    status: JobStatus
    block_reason: str | None
    created_at: str
    updated_at: str
    estimate_status: EstimateStatus | None
    estimate_seconds: Number | None
    estimate_filament_grams: Number | None
    not_before: str | None
    save_slice: bool
    save_slice_name: str | None
    allow_cached_slice: bool
    sliced_version_id: SlicedVersionId | None
    slice_cache_info: JsonObject | None
    pool_group_id: GroupId | None
    # BIZ-412: why a sliced job isn't starting yet ("Waiting for power slot"); None = nothing transient holds it
    waiting_reason: str | None = None
    materials: list[str]
    eligible_printers: list[EligiblePrinterOut]
    model_targets: list[ModelTargetOut]
    low_stock_warning: SpoolWarningOut | None


class QueuePoolOut(ApiModel):
    group_id: GroupId
    name: str
    project_id: ProjectId
    project_name: str | None
    queue_position: Number | None
    done: Number
    printing: Number
    left: Number
    warning: str | None


# --- slicer sends ------------------------------------------------------------------------------------------------------------------


class SlicerSendCreated(OpenModel):
    """What a send created: a job (`job_id`, `file_id`) or project work (`project_id`, `group_id`, `job_ids`). Each key is present
    only for its kind (serve with `response_model_exclude_unset=True`); a stored record may carry more, which pass through."""
    job_id: JobId | None = None
    file_id: FileId | None = None
    item_ids: list[ProjectItemId] | None = None
    project_id: ProjectId | None = None
    group_id: GroupId | None = None
    job_ids: list[JobId] | None = None


class SlicerSendOut(ApiModel):
    """`status` is the job's status, `deleted` when the job is gone, null for a project send."""
    send_id: str
    source_app: str
    created: SlicerSendCreated
    can_update: bool
    status: str | None


# --- dispatch explainer (BIZ-411) ---------------------------------------------------------------------------------------------


class DispatchVerdictOut(ApiModel):
    """One printer's or job's verdict: eligible, or the first rule that excludes it. `level` says whether the printer takes no
    queue work at all ("printer") or passes over this job ("job")."""
    eligible: bool
    reason: str | None
    rule: str | None
    level: Literal["printer", "job"] | None


class JobDispatchPrinterOut(DispatchVerdictOut):
    printer_id: PrinterId
    printer_name: str


class JobDispatchOut(ApiModel):
    job_id: JobId
    status: JobStatus
    job_reason: str | None          # why no printer looks at the job at all (its state, project, not-before), or None
    printers: list[JobDispatchPrinterOut]


class PrinterDispatchJobOut(DispatchVerdictOut):
    job_id: JobId
    name: str


class PrinterDispatchOut(ApiModel):
    printer_id: PrinterId
    printer_name: str
    eligible: bool                  # takes queue work now
    reason: str | None
    rule: str | None
    next_job_id: JobId | None       # the job it would claim next (first eligible in queue order)
    jobs: list[PrinterDispatchJobOut]
