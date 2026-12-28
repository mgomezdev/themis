"""Responses of `/api/v1/projects` (projects.py, project_children.py, project_groups.py, project_generate.py).

The project dict is built by `projects._project_dict`, its children by `_item_dict` / `_link_dict` / `_part_dict`, a print group by
`project_groups._dict` / `_full`. Keys a state can omit (a group target with no overrides, a group with no printer preference, a
generate group entry that did not pack) default to `None` and their routes use `response_model_exclude_unset=True`."""
from __future__ import annotations

from typing import Literal

from pydantic import Field, JsonValue

from ...enums import JobStatus
from .common import ApiModel, JsonObject, Number
from .literals import ItemKind, OrderType, PackRule, PaymentStatus, ProjectStage, ReviewLevel, ReviewTab
from ...ids import CustomerId, FileId, GroupId, JobId, PartId, PrinterId, ProjectId, ProjectItemId


class ProjectItemOut(ApiModel):
    id: ProjectItemId
    project_id: ProjectId
    file_id: FileId
    file_name: str
    quantity: int
    quantity_completed: int
    quantity_failed: int
    quantity_in_progress: int = Field(description="Copies on plates printing, or printed and waiting for their results")
    filament_manufacturer: str | None
    filament_type: str | None
    filament_subtype: str | None
    filament_color: str | None
    sort_order: int
    group_id: GroupId | None
    quantity_held: int
    kind: ItemKind
    source_ref: str | None
    pack_rule: PackRule
    min_bed_mm: JsonObject | None
    source_app: str | None
    send_id: str | None
    library_part_id: PartId | None
    part_name: str | None = Field(description="The library part's name; null for a file picked by hand")


class ProjectLinkOut(ApiModel):
    id: int
    project_id: ProjectId
    url: str
    label: str | None
    sort_order: int
    created_at: str


class ProjectPartOut(ApiModel):
    id: int
    project_id: ProjectId
    name: str
    quantity: int
    allocated: bool
    sort_order: int
    created_at: str
    unit_cost: Number | None
    library_part_id: PartId | None
    needs_file: bool = Field(description="A printed part of the library that came in without a file, so nothing prints it yet")


class ProjectCostsOut(ApiModel):
    filament: Number
    machine: Number
    labour: Number
    parts: Number
    machine_hours: Number
    labour_hours: Number
    total: Number


class ProjectOut(ApiModel):
    """A project as `projects._project_dict` returns it: every key is always present, a value may be null."""
    id: ProjectId
    name: str
    customer: str
    order_type: OrderType
    on_hold: bool
    hold_on_warning: bool
    due_date: str | None
    notes: str | None
    result_file_id: FileId | None
    source_app: str | None
    source_user: str | None
    source_layout_id: int | None
    external_ref: str | None
    amount_paid: Number | None
    price: Number | None
    payment_status: PaymentStatus
    price_visible: bool
    quote_accepted_at: str | None
    stage: ProjectStage
    customer_id: CustomerId | None
    customer_name: str | None
    created_at: str
    updated_at: str
    items: list[ProjectItemOut]
    links: list[ProjectLinkOut]
    parts: list[ProjectPartOut]
    costs: ProjectCostsOut
    jobs_total: int
    jobs_complete: int
    estimate_filament_grams_total: Number | None
    estimate_seconds_total: Number | None
    estimate_filament_grams_remaining: Number | None
    estimate_seconds_remaining: Number | None
    actual_filament_grams: Number | None
    actual_seconds: Number | None
    sliced_unprinted_filament_grams: Number | None = Field(description="Sliced for jobs that have not finished")
    sliced_unprinted_seconds: Number | None
    filament_cost_total: Number | None
    items_total: int          # BIZ-423: every copy counts (quantity 5 = 5 items)
    items_complete: int       # copies a finished print recorded; still-printing ones don't count
    items_failed: int
    items_held: int
    items_percent: int | None  # items_complete / items_total, whole percent rounded down; null with no items


class ProjectJobOut(ApiModel):
    id: JobId
    name: str | None
    plate_number: int
    project_plate_number: int | None    # "plate 2 of 3" among the project's jobs; null without a project
    project_plate_count: int | None
    status: JobStatus
    queue_position: Number | None
    assigned_printer_id: PrinterId | None
    block_reason: str | None
    outcome: str | None
    created_at: str
    updated_at: str
    completed_at: str | None
    file_name: str | None
    total_parts: Number


class GroupTargetOut(ApiModel):
    """`overrides`, `filament_profile` and `filament_map` are absent when the target has none."""
    target_key: str
    process_profile: str
    overrides: JsonObject | None = None
    filament_profile: str | None = None
    filament_map: list[JsonValue] | None = None


class GroupPoolOut(ApiModel):
    done: Number
    printing: Number
    left: Number


class GroupOut(ApiModel):
    """A print group. `printer_preference` is absent when the group has none; `pool` / `pool_warning` are null for a fixed group."""
    id: GroupId
    project_id: ProjectId
    name: str
    sort_order: int
    is_default: bool
    strategy: str
    envelope_x: Number | None
    envelope_y: Number | None
    mix_colours: bool
    targets: list[GroupTargetOut]
    max_parts: int | None
    overrides: JsonObject | None
    printer_preference: JsonObject | None = None
    pool: GroupPoolOut | None
    pool_warning: str | None
    pool_waiting: Number | None


class GenerateJobOut(ApiModel):
    id: JobId
    group_id: GroupId
    uploaded_file_id: FileId
    plate_number: int
    queue_position: Number | None
    status: JobStatus


class GenerateFileOut(ApiModel):
    id: FileId
    original_filename: str
    folder: str | None
    plate_count: int
    pack_reused: bool
    cached_plates: int


class GenerateGroupOut(ApiModel):
    """One print group's outcome. A pool that left nothing to pack has only `id`, `pool`, `pool_parts` (and `warning`); a packed group
    has `pack_bed_x` / `pack_bed_y` (and `pool_parts` when it also had a pool, `warning` when no printer can take its jobs)."""
    id: GroupId
    pool: bool | None = None
    pool_parts: Number | None = None
    pack_bed_x: Number | None = None
    pack_bed_y: Number | None = None
    warning: str | None = None


class GenerateOut(ApiModel):
    project_id: ProjectId
    jobs: list[GenerateJobOut]
    files: list[GenerateFileOut]
    eligible_printer_ids: list[PrinterId]
    pack_bed_x: Number
    pack_bed_y: Number
    groups: list[GenerateGroupOut]


class ReviewCheckOut(ApiModel):
    level: ReviewLevel
    tab: ReviewTab
    message: str
    group_id: GroupId | None
    item_id: ProjectItemId | None


class ReviewOut(ApiModel):
    checks: list[ReviewCheckOut]
    open: int


class FailureOut(ApiModel):
    id: int
    project_item_id: ProjectItemId
    file_name: str | None
    job_id: JobId
    printer_id: PrinterId | None
    printer_name: str | None
    quantity_failed: int
    created_at: str | None
    resolution: str | None
    moved_to_project_id: ProjectId | None   # BIZ-353: resolution "moved" — the project the held parts went to
    snapshot: bool              # BIZ-404: the job's closeout saved a plate snapshot (GET /jobs/{job_id}/closeout/snapshot)


class HeldPartOut(ApiModel):
    """One project item with parts held for review (`GET /projects/held-parts`)."""
    project_id: ProjectId
    project_name: str
    customer: str | None
    item_id: ProjectItemId
    file_id: FileId
    file_name: str
    quantity_held: int
    group_name: str | None


class HeldResolvedOut(ApiModel):
    requeued_job_ids: list[JobId]


class ReprintFilamentOut(ApiModel):
    manufacturer: str | None
    type: str | None
    subtype: str | None
    color: str | None


class ReprintItemOut(ApiModel):
    """One item of `GET /projects/{id}/reprint`: what a reprint of it would carry. `source` says where the filament came from:
    `snapshot` = what was loaded when it last printed; `no_match` = it has a print record that does not single out its filament
    (the item's own ask); `item` = no print record (the item's own ask)."""
    item_id: ProjectItemId
    file_id: FileId
    file_name: str
    quantity: int
    group_id: GroupId | None
    group_name: str | None
    filament: ReprintFilamentOut
    source: Literal["snapshot", "no_match", "item"]
    job_id: JobId | None
    printer_name: str | None
    model_uuid: str | None
    model_label: str | None
    process_profile: str | None
    settings_as_printed: bool       # the group's printer model, profile, overrides and colour map come back as printed


class ReprintPreviewOut(ApiModel):
    project_id: ProjectId
    items: list[ReprintItemOut]


class SavedPartsOut(ApiModel):
    saved: int = Field(description="Library parts the project's STL items now belong to because of this call")
