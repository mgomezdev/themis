from typing import Any, Optional
from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column
from .database import Base
from .enums import EstimateStatus, JobStatus
from .ids import CustomerId, FileId, GroupId, JobId, OrderId, PartId, PaymentId, PrinterId, ProjectId, ProjectItemId, SlicedVersionId, TagId


class SlicerSend(Base):
    __tablename__ = "slicer_sends"
    send_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_app: Mapped[str] = mapped_column(String(32))
    request_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))


class Printer(Base):
    __tablename__ = "printers"

    id: Mapped[PrinterId] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    topology: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    topology_config: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    topology_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    topology_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    printer_type: Mapped[str] = mapped_column(String(50))
    # Plugin-declared identity (BIZ-251/262): which plugin serves this printer and which of its models it is.
    plugin_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    manufacturer_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The core registry's stable UUID for this model (BIZ-262); survives plugin upgrade/removal. Set on create from the identity.
    model_uuid: Mapped[str | None] = mapped_column(String(36), nullable=True)
    connection_config: Mapped[dict[str, Any]] = mapped_column(JSON)
    awaiting_plate_clear: Mapped[bool] = mapped_column(Boolean, default=False)
    orca_printer_profiles: Mapped[list[Any]] = mapped_column(JSON, default=list)
    # Advanced per-printer escape hatch (BIZ-294): a raw slicer machine profile that wins over the model mapping, for custom presets
    # and printers with no registered model. Normally NULL: the profile comes from `printer_model_slicer_profiles` + `nozzle_variant`.
    machine_profile_override: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # The physical nozzle, {"diameter_mm": 0.6, "flow": "standard"|"high_flow"}; NULL = the model's default variant (BIZ-294).
    nozzle_variant: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    queue_on: Mapped[bool] = mapped_column(Boolean, default=True)
    # Why Themis switched this printer's queue off by itself (failed prints in a row); cleared when the queue is switched on.
    queue_paused_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # BIZ-414: Themis put the printer on hold (services/printer_holds.py): "external" | "alarm" | "halt" | "offline"; None = not
    # held. The queue stays on; a person resumes it (an external-use hold also ends at plate-cleared).
    hold_kind: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    hold_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    hold_at: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # BIZ-412 power budget (services/power_budget.py): heat-up draw estimate in watts (None = default) and a circuit label;
    # the heating limits apply per circuit (None = the shared default circuit).
    heat_watts: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    power_circuit: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    pinned_slicer_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    loaded_filaments: Mapped[list[Any]] = mapped_column(JSON, default=list)
    build_plate_type: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    no_snapshots_while_idle: Mapped[bool] = mapped_column(Boolean, default=False)
    bed_x_mm: Mapped[float] = mapped_column(Float, default=256.0)
    bed_y_mm: Mapped[float] = mapped_column(Float, default=256.0)
    # BIZ-363: build height for the Review fit check; NULL = the machine profile's printable height, else unknown.
    bed_z_mm: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # BIZ-403: the availability schedule whose start/end events switch this printer's queue on/off (services/schedules.py);
    # `schedule_paused` = a person switched the queue off, so events are ignored until they resume it; the last event applied
    # (UTC ISO) is how missed events are caught up after a restart.
    schedule_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)   # no DB FK (SQLite cannot drop one); deleting a schedule detaches its printers
    schedule_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    schedule_last_event_at: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    lifetime_job_count: Mapped[int] = mapped_column(Integer, default=0)
    lifetime_print_seconds: Mapped[int] = mapped_column(Integer, default=0)
    # Per-printer override of the shop-wide machine rate ($ per hour of print time); null = use the shop rate.
    machine_rate_per_hour: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # The `gcode.produce` plugin this printer slices with (BIZ-291); NULL = the capability default. Not a FK: a plugin may go dormant.
    preferred_slicer_plugin_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # This printer's slicer setting overrides ({curated key: value}, e.g. brim type); the job's overrides and the project file's own
    # preset changes win over them (services/slice_overrides). NULL = none.
    slice_overrides: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    # BIZ-358: the process preset a "Printer default" job config (print_profile == "") slices with; NULL = none set.
    default_process_profile: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    # BIZ-358: takes jobs in any loaded colour but never a multicolour one (filament_map of 2+ colours).
    single_colour_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # BIZ-365: flag the printer (Fleet warning) / stop it claiming queue work at this many waived parts; 0 = off. While
    # `test_print_job_id` is set the printer claims only that job.
    waiver_flag_at: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    waiver_stop_at: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    test_print_job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    test_print_waiver_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)       # the waiver that test print is for
    # BIZ-369: set only by a successful connection (test or first live connection); only configured printers claim queue work.
    # `config_error` is the last test failure / missing-field reason.
    configured: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    config_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class PrinterModelRecord(Base):
    """A printer model known to Themis (BIZ-262): a stable UUID keyed to the supplying plugin's own model key. Plugins contribute
    declarations; core owns the identity. Rows are never deleted or re-keyed: `declared` goes False when no registered plugin
    declares the key any more (the model is dormant while printers/files reference it). `enabled` is the user's subset for
    setup and eligibility pickers."""
    __tablename__ = "printer_models"
    __table_args__ = (UniqueConstraint("plugin_id", "manufacturer_id", "model_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    plugin_id: Mapped[str] = mapped_column(String(64))
    manufacturer_id: Mapped[str] = mapped_column(String(64))
    model_id: Mapped[str] = mapped_column(String(64))
    manufacturer_name: Mapped[str] = mapped_column(String(255), default="")
    display_name: Mapped[str] = mapped_column(String(255), default="")
    bed_x_mm: Mapped[float] = mapped_column(Float, default=256.0)
    bed_y_mm: Mapped[float] = mapped_column(Float, default=256.0)
    toolheads: Mapped[int] = mapped_column(Integer, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    declared: Mapped[bool] = mapped_column(Boolean, default=True)
    default_slicer_plugin_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class PrintConversionDefault(Base):
    __tablename__ = "print_conversion_defaults"

    input_kind: Mapped[str] = mapped_column(String(24), primary_key=True)
    output_kind: Mapped[str] = mapped_column(String(24), primary_key=True)
    provider_plugin_id: Mapped[str] = mapped_column(String(64))


class BrandConversionPreference(Base):
    __tablename__ = "brand_conversion_preferences"

    manufacturer_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider_plugin_id: Mapped[str] = mapped_column(String(64))


class PrinterModelSlicerProfile(Base):
    """Which slicer machine profile a printer model uses, per slicing provider and nozzle variant (BIZ-294). Set once per model, not
    per printer: ten identical printers need zero per-printer entry; only a physical difference (nozzle diameter / high-flow) picks
    another row via `printers.nozzle_variant`. Keyed per provider because profile names are provider-specific. Exactly one
    `is_default` row per (model, provider) (partial unique index). `provider_plugin_id` is not a FK: a plugin may go dormant."""
    __tablename__ = "printer_model_slicer_profiles"
    __table_args__ = (
        UniqueConstraint("model_uuid", "provider_plugin_id", "nozzle_diameter_mm", "flow"),
        Index("ux_printer_model_slicer_profiles_default", "model_uuid", "provider_plugin_id", unique=True,
              sqlite_where=text("is_default = 1")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    model_uuid: Mapped[str] = mapped_column(ForeignKey("printer_models.id"), index=True)
    provider_plugin_id: Mapped[str] = mapped_column(String(64))
    nozzle_diameter_mm: Mapped[float] = mapped_column(Float)
    flow: Mapped[str] = mapped_column(String(16), default="standard")   # standard | high_flow
    machine_profile: Mapped[str] = mapped_column(String(255))
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)


class FileMachineEligibility(Base):
    """Which printer models a pre-sliced G-code file may be sent to (BIZ-263). A file is `eligibility_known` once a user set
    it or Themis recorded it from a slice; known + these rows is the whole set (core model UUIDs, never free text).
    `source`: manual | target (the model it was sliced for) | equivalent (a registry-declared equivalent of the target) | backfill."""
    __tablename__ = "file_machine_eligibility"
    __table_args__ = (UniqueConstraint("file_id", "model_uuid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[FileId] = mapped_column(ForeignKey("uploaded_files.id", ondelete="CASCADE"), index=True)
    model_uuid: Mapped[str] = mapped_column(ForeignKey("printer_models.id"), index=True)
    source: Mapped[str] = mapped_column(String(16), default="manual")


class FileLink(Base):
    """A person's link (BIZ-392) from a pre-sliced library file to a library model file it prints. Not a slice-cache entry:
    `sliced_versions` is Themis's own slices only, which the cache may reuse."""
    __tablename__ = "file_links"
    __table_args__ = (UniqueConstraint("sliced_file_id", "model_file_id", "target_kind", "target_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    sliced_file_id: Mapped[FileId] = mapped_column(ForeignKey("uploaded_files.id", ondelete="CASCADE"))
    model_file_id: Mapped[FileId] = mapped_column(ForeignKey("uploaded_files.id", ondelete="CASCADE"), index=True)
    # The part of the model it prints (v098): "file" (an STL, or a whole-file link made before v098) | "3mf_plate" (ref =
    # plate number) | "3mf_object" (ref = object id); ref '' for "file". `target_label` is what the UI shows.
    target_kind: Mapped[str] = mapped_column(String(20), default="file", server_default="file")
    target_ref: Mapped[str] = mapped_column(String(64), default="", server_default="")
    target_label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))


class Part(Base):
    """A thing Themis's user makes, buys or assembles, on its own terms: it needs no file (v103, `services/part_library.py`)."""
    __tablename__ = "parts"

    id: Mapped[PartId] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    name_key: Mapped[str] = mapped_column(String(255), unique=True)      # the name without case or extra spaces
    kind: Mapped[str] = mapped_column(String(20), default="printed", server_default="printed")   # printed | purchased | assembly
    part_number: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    supplier: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    url: Mapped[Optional[str]] = mapped_column(String(2000), nullable=True)
    unit_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # The file used without asking. One column, so there can't be two; always one of the part's files (`drop_stale_defaults`).
    default_file_id: Mapped[Optional[FileId]] = mapped_column(ForeignKey("uploaded_files.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[str] = mapped_column(String(40))


class PartFile(Base):
    """A library file, or a plate / object of it, that makes a printed part (v103). Each makes one part; several objects of one
    file can together be one part."""
    __tablename__ = "part_files"
    __table_args__ = (UniqueConstraint("file_id", "target_kind", "target_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    part_id: Mapped[PartId] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[FileId] = mapped_column(ForeignKey("uploaded_files.id", ondelete="CASCADE"))
    target_kind: Mapped[str] = mapped_column(String(20), default="file", server_default="file")   # as FileLink.target_kind
    target_ref: Mapped[str] = mapped_column(String(64), default="", server_default="")
    target_label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))


class PartComponent(Base):
    """`quantity` of a part inside an assembly (v103)."""
    __tablename__ = "part_components"
    __table_args__ = (UniqueConstraint("assembly_id", "part_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    assembly_id: Mapped[PartId] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"))
    part_id: Mapped[PartId] = mapped_column(ForeignKey("parts.id", ondelete="RESTRICT"), index=True)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class UploadedFile(Base):
    __tablename__ = "uploaded_files"
    __table_args__ = (
        Index("ix_uploaded_files_folder", "folder"),
        Index("ix_uploaded_files_content_hash", "content_hash"),
    )

    id: Mapped[FileId] = mapped_column(primary_key=True)
    original_filename: Mapped[str] = mapped_column(String(512))
    # Legacy only: an absolute filesystem path, kept solely so migrate_legacy_uploads()
    # can locate pre-library-index rows (relative_path == "") that predate it. Never
    # written for any row that has relative_path set — the absolute path on disk is
    # always computed fresh via library_scanner.library_abs_path(), since the library
    # root differs between local dev and the container and a persisted absolute path
    # from one is not valid in the other.
    stored_path: Mapped[str] = mapped_column(String(1024), default="")
    plates: Mapped[list[Any]] = mapped_column(JSON, default=list)
    uploaded_at: Mapped[str] = mapped_column(String(32))
    # Library index fields (filesystem is the source of truth; these cache it).
    relative_path: Mapped[str] = mapped_column(String(1024), default="")
    folder: Mapped[str] = mapped_column(String(1024), default="/")
    size_bytes: Mapped[int] = mapped_column(default=0)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    mtime: Mapped[float] = mapped_column(Float, default=0.0)
    missing: Mapped[bool] = mapped_column(Boolean, default=False)
    # Pre-sliced G-code only (BIZ-263): False = legacy/unknown machine eligibility (never treated as a confirmed match);
    # True = `file_machine_eligibility` is the complete set of printer models this file may be sent to.
    eligibility_known: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    # Project-generated packs only (BIZ-193): hash of the pack inputs (STL hashes x quantities, bed, pack mode), so an
    # identical later generation can reuse this 3MF instead of re-packing.
    pack_recipe_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Job history files only (BIZ-441): set when a read found bytes that no longer match `content_hash` (changed or damaged
    # outside Themis). A damaged file is never reused by the slice cache or pack reuse.
    damaged: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    # A person removed the file and only the job history needs the row (v106). Always `missing` too: `missing` alone is a lost file.
    removed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))

    @classmethod
    def in_library(cls) -> Any:
        """SQL: a file of the library as people see it, lost ones too: no job history file, none a person removed."""
        return ~cls.in_history() & cls.removed.is_(False)

    @classmethod
    def in_history(cls) -> Any:
        """SQL: the row is a job history file (its key carries `library_store.HISTORY_PREFIX`), not a library file."""
        # exact-case (SQLite's LIKE is case-insensitive): matches `library_store.is_history_key`
        return func.substr(cls.relative_path, 1, len("job-history:/")) == "job-history:/"


class SlicedVersion(Base):
    """A cached slice (BIZ-191): the library file `file_id` (.gcode / .gcode.3mf) is what the model `source_file_id`
    sliced to with these settings. `cache_key` hashes every input that changes the output (see services/slice_cache);
    the preset-content hash and slicer version are kept apart from it and only decide whether the version is stale."""
    __tablename__ = "sliced_versions"
    # Never reuse an id: jobs.sliced_version_id must not silently start pointing at a newer, unrelated version.
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[SlicedVersionId] = mapped_column(primary_key=True)
    file_id: Mapped[FileId] = mapped_column(ForeignKey("uploaded_files.id", ondelete="CASCADE"), unique=True)
    source_file_id: Mapped[Optional[FileId]] = mapped_column(
        ForeignKey("uploaded_files.id", ondelete="SET NULL"), nullable=True, index=True)
    source_content_hash: Mapped[str] = mapped_column(String(64), default="")
    plate_number: Mapped[int] = mapped_column(Integer, default=1)
    machine_preset: Mapped[str] = mapped_column(String(255))
    process_preset: Mapped[str] = mapped_column(String(512))
    filament_presets: Mapped[list[Any]] = mapped_column(JSON, default=list)
    nozzle_sizes_mm: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    extra_config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    tool_index: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    filament_map: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    artifact_kind: Mapped[str] = mapped_column(String(16))   # gcode | gcode_3mf
    cache_key: Mapped[str] = mapped_column(String(64), index=True)
    provider_plugin_id: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    preset_content_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    slicer_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    slicer_pinned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    filament_type: Mapped[str] = mapped_column(String(100), default="any")
    filament_color: Mapped[str] = mapped_column(String(20), default="any")
    estimated_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    filament_grams: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    filament_breakdown: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    created_from_job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)   # plain int: jobs get deleted
    slice_warnings: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32))


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[TagId] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    color: Mapped[str] = mapped_column(String(20), default="#64748b")
    category: Mapped[str] = mapped_column(String(50), default="")
    created_at: Mapped[str] = mapped_column(String(32), default="")


class FileTag(Base):
    __tablename__ = "file_tags"
    __table_args__ = (
        Index("ix_file_tags_tag_id", "tag_id"),
    )

    file_id: Mapped[FileId] = mapped_column(
        ForeignKey("uploaded_files.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[TagId] = mapped_column(
        ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True
    )


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[OrderId] = mapped_column(primary_key=True)
    order_type: Mapped[str] = mapped_column(String(20))  # "customer" | "internal"
    customer: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(255))
    due_date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    on_hold: Mapped[bool] = mapped_column(Boolean, default=False)
    parts: Mapped[list[Any]] = mapped_column(JSON, default=list)
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))
    # Payment tracking, for future profit/loss reporting.
    amount_paid: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    payment_status: Mapped[str] = mapped_column(String(20), default="unpaid", server_default="unpaid")


class Job(Base):
    __tablename__ = "jobs"
    # What a person called this job; NULL = the default "Plate N" (v107).
    name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    min_bed_mm: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    printer_preference: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    planned_printer_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)   # BIZ-397: fleet timeline plan (no DB FK)
    source_app: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    send_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    # Never reuse an id: events, webhooks and logs name a job by it (v054).
    __table_args__ = (
        Index("ix_jobs_status_queue_position", "status", "queue_position"),
        Index("ix_jobs_project_id", "project_id"),
        Index("ix_jobs_order_id", "order_id"),
        Index("ix_jobs_uploaded_file_id", "uploaded_file_id"),
        Index("ix_jobs_assigned_printer_id", "assigned_printer_id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[JobId] = mapped_column(primary_key=True)
    uploaded_file_id: Mapped[FileId] = mapped_column(ForeignKey("uploaded_files.id"))
    plate_number: Mapped[int] = mapped_column(default=1)
    order_id: Mapped[Optional[OrderId]] = mapped_column(ForeignKey("orders.id"), nullable=True)
    assigned_printer_id: Mapped[Optional[PrinterId]] = mapped_column(ForeignKey("printers.id"), nullable=True)
    queue_position: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    status: Mapped[JobStatus] = mapped_column(String(20), default=JobStatus.QUEUED)
    project_id: Mapped[Optional[ProjectId]] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    block_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # What the slicer warned about for the G-code this job prints (a list of sentences; null = nothing).
    slice_warnings: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    # A slice with warnings waits as `sliced` + `warning_held` until released. The job's own choice; NULL = follow its
    # project's setting, on without a project.
    hold_on_warning: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    warning_held: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Printer id -> all unmatched model filament numbers, captured by the fleet-wide block sweep.
    unmatched_filaments: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    # The user confirmed sending a pre-sliced file whose machine eligibility is unknown (BIZ-263).
    eligibility_confirmed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    overrides: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))
    completed_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    outcome: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    project_item_quantities: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # BIZ-362: the pool (print group) this plate was packed from at claim time; plain int, no FK (the group may be deleted).
    pool_group_id: Mapped[Optional[GroupId]] = mapped_column(Integer, nullable=True, index=True)
    # --- Actual values (set at production slice time, before GcodeFile deleted) ---
    actual_filament_grams: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    actual_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)   # the slicer's estimate for what was sent
    # What the printer measured (v108): warm-up and calibration included, pauses not. NULL = the printer didn't report it.
    printed_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    actual_filament_breakdown: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    deduction_skipped: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    # Why filament usage was not recorded for this job (inventory tracking suspended / no starting weight); null otherwise.
    deduction_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Set (once) by the `job_complete.maintenance` subscriber in the transaction that bumps the printer's wear counters: the
    # idempotency key that keeps a redelivered `job.complete` event from counting the job twice (BIZ-269).
    maintenance_accrued: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # --- Estimate values (set after background test slice) ---
    estimate_token: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    estimate_status: Mapped[Optional[EstimateStatus]] = mapped_column(String(20), nullable=True)
    estimate_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    estimate_filament_grams: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    estimate_filament_breakdown: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    estimate_preset_label: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    # Manually-entered cost of the filament used for this job, for profit/loss reporting.
    filament_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # The printer this job actually ran on. Unlike assigned_printer_id it survives failure/cancel, so fleet
    # analytics can attribute outcomes to a printer.
    # Plain integer (no FK — see v025); delete_printer nulls it.
    printed_on_printer_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # BIZ-423: the job's customer (the project's for a project job, else optionally picked by staff), and the frozen record of
    # what was printed, written once when the job is sent to a printer (services/print_record.py). Plain integer, no FK (a FK
    # column can't be dropped on rollback); delete_customer nulls it.
    customer_id: Mapped[Optional[CustomerId]] = mapped_column(Integer, nullable=True, index=True)
    print_record: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    # UTC ISO instant before which the queue engine won't start this job (None = as soon as possible).
    not_before: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    # --- Slicing cache (BIZ-191) ---
    # Save this job's production slice to the library as a cached version, under this name (None = default name).
    save_slice: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    save_slice_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # When a printer claims the job, print a matching cached version instead of slicing.
    allow_cached_slice: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # The cached version this job prints / printed. Plain int (an FK column can't be dropped by SQLite's ALTER, so
    # v033 couldn't be rolled back); safe because sliced_versions never reuses an id (AUTOINCREMENT) — a deleted
    # version leaves a pointer that resolves to nothing, never to a newer, unrelated version.
    sliced_version_id: Mapped[Optional[SlicedVersionId]] = mapped_column(Integer, nullable=True)
    # Latest cache decision + save outcome, for debugging (shape: services/slice_cache.py).
    slice_cache_info: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    # --- Plate closeout (BIZ-404) ---
    # The printed plate's object labels + footprints, copied from its GcodeFile at print start (geometry only: nothing
    # links an object to a part). Labels skipped during the print (BIZ-396). The closeout the operator recorded:
    # {"objects": {label: {"state": "failed"|"not_printed", "project_item_id", "skipped"}}, "whole_plate_failed",
    #  "snapshot": bool, "at"} (services/print_results.py).
    plate_objects: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    skipped_objects: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    plate_closeout: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)

    @property
    def best_seconds(self) -> int | None:
        """Print time for totals: the measured time where there is one, else the slicer's estimate."""
        return self.printed_seconds if self.printed_seconds is not None else self.actual_seconds


class JobPrinterConfig(Base):
    overrides: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    __tablename__ = "job_printer_configs"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobId] = mapped_column(ForeignKey("jobs.id"))
    printer_id: Mapped[PrinterId] = mapped_column(ForeignKey("printers.id"))
    print_profile: Mapped[str] = mapped_column(String(512))
    filament_profile: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    filament_id: Mapped[Optional[int]] = mapped_column(nullable=True)
    # Provider-namespaced "specific material" ask (v036); `filament_id` is the legacy Spoolman mirror, written while the provider is Spoolman
    material_provider: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    material_ref: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Filament ask — "any" means no constraint (never null/blank; see v012 migration)
    filament_type: Mapped[str] = mapped_column(String(100), nullable=False, server_default="any")
    filament_color: Mapped[str] = mapped_column(String(20), nullable=False, server_default="any")
    # The filament ask as a tuple (spec 2026-10-19-filament-matching): NULL = undefined (matches anything). `ask_subtype` "any" is
    # a real value (the subtype wildcard), never "undefined". The legacy filament_type/filament_color columns are history only.
    ask_manufacturer: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    ask_type: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ask_subtype: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ask_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    tool_index: Mapped[Optional[int]] = mapped_column(nullable=True)
    filament_map: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    # The slots chosen at claim time (`[{model_filament, slot}]`, filament_matching.SlotUse): slicing, the print and the spool
    # deduction all follow this plan instead of re-matching a slot list that may have changed since.
    slot_plan: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    topology_revision: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    slice_failed: Mapped[bool] = mapped_column(Boolean, default=False)
    slice_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Set when this row was materialized from a JobModelTarget ("any printer of this model"); null = explicit pick.
    # Plain integer, no FK (see v025/v031): SQLite can't DROP a column inside a table-level FOREIGN KEY, and the
    # rows are always deleted with their target explicitly.
    model_target_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # One config per (job, printer); created by v031 for existing DBs, declared here for fresh ones.
    __table_args__ = (
        Index("ix_job_printer_configs_printer_id", "printer_id"),
        Index("ux_job_printer_configs_job_printer", "job_id", "printer_id", unique=True),
        Index("ux_job_printer_configs_target_printer", "model_target_id", "printer_id", unique=True,
              sqlite_where=text("model_target_id IS NOT NULL")),
    )


class JobModelTarget(Base):
    overrides: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    """A job eligible on *any* printer of the model `model_uuid` (BIZ-294; was keyed by the printers' machine profile). The queue
    engine materializes it into per-printer `JobPrinterConfig` rows (services/model_targets.py), so everything
    downstream keeps looking configs up by (job, printer). Slot-specific asks (tool_index) don't apply here."""
    __tablename__ = "job_model_targets"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobId] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    # NULL = "Any printer" (BIZ-357): every printer, including ones with no registry model and ones added later.
    model_uuid: Mapped[Optional[str]] = mapped_column(ForeignKey("printer_models.id"), index=True, nullable=True)
    print_profile: Mapped[str] = mapped_column(String(512))
    filament_profile: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    filament_id: Mapped[Optional[int]] = mapped_column(nullable=True)
    material_provider: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    material_ref: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    filament_type: Mapped[str] = mapped_column(String(100), default="any", server_default="any")
    filament_color: Mapped[str] = mapped_column(String(20), default="any", server_default="any")
    # The filament ask as a tuple (spec 2026-10-19-filament-matching): NULL = undefined (matches anything). `ask_subtype` "any" is
    # a real value (the subtype wildcard), never "undefined". The legacy filament_type/filament_color columns are history only.
    ask_manufacturer: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    ask_type: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ask_subtype: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ask_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    filament_map: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)


class GcodeFile(Base):
    __tablename__ = "gcode_files"
    __table_args__ = (
        Index("ix_gcode_files_job_printer", "job_id", "printer_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobId] = mapped_column(ForeignKey("jobs.id"))
    printer_id: Mapped[PrinterId] = mapped_column(ForeignKey("printers.id"))
    path: Mapped[str] = mapped_column(String(1024))
    filament_grams: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    estimated_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # The slicing-cache key inputs this artifact was sliced from (slice_cache.CacheKeyInputs.as_dict; null for a
    # pre-sliced file or an uncacheable source) — so a job flagged "save" after slicing can still be saved (BIZ-192).
    slice_inputs: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    # BIZ-404: the plate's object labels + footprints (+ bed), PlateObjects.to_json(); null when the artifact has none.
    plate_objects: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    # BIZ-423: what sliced it, {"provider", "name", "version"} (slice_cache.slicer_identity); null for pre-sliced/cached artifacts.
    slicer: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)


class QueueConfig(Base):
    __tablename__ = "queue_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    check_interval_minutes: Mapped[int] = mapped_column(default=5)
    # A printer offline this many minutes is "dead": its running job fails and goes back to the top of the queue. Shorter outages
    # change nothing, so a flaky network does not keep reprocessing the queue. 0 = never declared dead.
    printer_dead_after_minutes: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    # A part is held after failing on this many different printers (BIZ-364).
    part_retry_limit: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    # A printer is waived for a part after this many failures of it there (BIZ-365).
    waive_after: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    # Fleet-wide waiver thresholds (0 = off): a printer with this many waived parts is flagged / takes no more queue work.
    # A printer's own `waiver_flag_at` / `waiver_stop_at`, when set, wins.
    waiver_flag_at: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    waiver_stop_at: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # How a NEW print group packs: "pool" (each printer packs its own next plate when it picks the group up) or "fixed" (packed
    # once at generate, for one bed size). A group's own strategy can be changed on the project page.
    default_group_strategy: Mapped[str] = mapped_column(String(20), default="pool", server_default="pool")
    # What a finished project plate cleared WITHOUT results is taken to mean (services/print_results.py): a completed print
    # "assume_good" (every part credited) or "ask" (left awaiting results); a failed print "assume_failed" (every part printed
    # again) or "ask". A person's report always wins over the default.
    plate_clear_complete: Mapped[str] = mapped_column(String(20), default="assume_good", server_default="assume_good")
    plate_clear_failed: Mapped[str] = mapped_column(String(20), default="assume_failed", server_default="assume_failed")
    # A printer's queue is switched off after this many failed prints in a row (0 = never); `printers.queue_paused_reason` says why.
    pause_after_failed_prints: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    # Set by the upgrade that introduced the defaults: plates finished before it never get one (None = no such history).
    plate_clear_since: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    operator_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    snapshot_interval_seconds: Mapped[int] = mapped_column(Integer, default=2)
    estimates_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Lowest alarm severity that raises a `printer.alarm` webhook/notification (info < warning < error < fatal).
    alarm_min_severity: Mapped[str] = mapped_column(String(10), default="warning", server_default="warning")
    # BIZ-414 printer holds: an alarm at/above this severity holds the printer (None = never); a print the printer halted
    # (runout, fault) holds it; offline this many minutes holds it (0 = never); a print Themis didn't send holds it.
    hold_alarm_severity: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    hold_on_print_halt: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    hold_offline_minutes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    hold_on_external_use: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # BIZ-412 staggered starts: at most this many printers (or watts) heating at once per circuit (0 = no limit); a printer
    # leaves the heat-up phase when its bed reaches target, it starts printing, or after heating_timeout_minutes.
    max_heating_printers: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_heating_watts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    heating_timeout_minutes: Mapped[int] = mapped_column(Integer, default=15, server_default="15")
    # Slicing cache (BIZ-191): True = automatic reuse reslices a cached version whose presets/slicer changed since it
    # was sliced; False = it is still printed (flagged stale), pinning a known-good print across profile updates.
    slice_cache_use_latest_settings: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # BIZ-403: IANA timezone for availability schedules and priority timeblocks (was the server-local clock).
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")


class CostConfig(Base):
    """Shop-wide cost model (singleton id=1): hourly machine and labour rates, applied live to every project's
    expenses (changing a rate re-prices past jobs — nothing is snapshotted at print time)."""
    __tablename__ = "cost_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    machine_rate_per_hour: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    labour_rate_per_hour: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")


class SpoolmanConfig(Base):
    __tablename__ = "spoolman_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    api_key: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    sync_interval_minutes: Mapped[int] = mapped_column(Integer, default=15)
    # last_sync_at: last time a sync attempt *succeeded*. last_attempt_at: last
    # attempt regardless of outcome (drives the sync-interval polling cadence).
    last_sync_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_attempt_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_sync_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_sync_error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Low-inventory alerts (event `spool.low`): grams below which a spool alerts. A per-filament override
    # ({spoolman filament id (str): grams}) wins over the default; neither set = no alerts.
    low_stock_default_g: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    low_stock_overrides: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    # Spool ids already alerted while below their threshold, so each drop alerts once (cleared on refill).
    low_stock_alerted: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)


class Customer(Base):
    __tablename__ = "customers"
    # Sign-in and the duplicate check compare without case (v109 makes it non-unique on an install that already has such a pair).
    __table_args__ = (Index("ux_customers_email_lower", text("lower(email)"), unique=True),)

    id: Mapped[CustomerId] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    # Optional (BIZ-423): a customer needs email or phone, and name or company. Unique when set; portal login is by email.
    email: Mapped[Optional[str]] = mapped_column(String(255), unique=True, nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(String(32))
    phone: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    company: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    @property
    def display_name(self) -> str:
        """What to call the customer: the name, else the company (one of the two is required)."""
        return self.name or self.company or ""


PROJECT_STAGES = ("draft", "planning", "queued")


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[ProjectId] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    customer: Mapped[str] = mapped_column(String(255), default="")
    order_type: Mapped[str] = mapped_column(String(20), default="internal")  # "customer" | "internal"
    on_hold: Mapped[bool] = mapped_column(Boolean, default=False)
    due_date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # machine_uuid / process_uuid kept for backward-compat (legacy generate flow); not shown in UI
    machine_uuid: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    process_uuid: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    result_file_id: Mapped[Optional[FileId]] = mapped_column(
        ForeignKey("uploaded_files.id", ondelete="SET NULL"), nullable=True
    )
    order_id: Mapped[Optional[OrderId]] = mapped_column(ForeignKey("orders.id"), nullable=True)
    source_app: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    source_user: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    source_layout_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # The companion app's own id for this project (BIZ-172): unique together with `source_app`, so a retried create returns the
    # existing project. Separate from the Ordinus-specific `source_layout_id`.
    external_ref: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))
    share_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    share_token_created_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Payment tracking, for future profit/loss reporting.
    amount_paid: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Quoted total for the project; outstanding balance = price - amount_paid.
    price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    payment_status: Mapped[str] = mapped_column(String(20), default="unpaid", server_default="unpaid")
    # Whether the customer portal shows this project's quote (price, paid, balance). Staff decide; default hidden.
    price_visible: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # When the customer accepted the shown quote; cleared if the price changes afterwards.
    quote_accepted_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    stage: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    hold_on_warning: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")   # for jobs with no choice of their own
    customer_id: Mapped[Optional[CustomerId]] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL"), nullable=True
    )
    # Set by migration v032 when this project was created from a legacy customer order (provenance; plain int).
    converted_from_order_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        Index("ix_projects_customer_id", "customer_id"),
        UniqueConstraint("share_token", name="uq_projects_share_token"),
        Index("ux_projects_source_external_ref", "source_app", "external_ref", unique=True,
              sqlite_where=text("external_ref IS NOT NULL")),
    )


class ProjectItem(Base):
    __tablename__ = "project_items"
    __table_args__ = (
        Index("ix_project_items_project_id", "project_id"),
        Index("ix_project_items_file_id", "file_id"),
    )
    min_bed_mm: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    source_app: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    send_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)

    id: Mapped[ProjectItemId] = mapped_column(primary_key=True)
    project_id: Mapped[ProjectId] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE")
    )
    file_id: Mapped[FileId] = mapped_column(
        ForeignKey("uploaded_files.id", ondelete="RESTRICT")
    )
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    quantity_completed: Mapped[int] = mapped_column(Integer, default=0)
    quantity_failed: Mapped[int] = mapped_column(Integer, default=0)
    # What the item is (BIZ-356): "stl" | "3mf_object" (source_ref = object id) | "3mf_plate" (source_ref = plate number) |
    # "gcode" (source_ref = plate of a .gcode.3mf, else 1); its packing rule "split" | "together" | "solo" | "locked"; and the
    # file's content hash when the object/plate was picked (a changed file must be re-picked).
    kind: Mapped[str] = mapped_column(String(20), default="stl", server_default="stl")
    source_ref: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    pack_rule: Mapped[str] = mapped_column(String(20), default="split", server_default="split")
    source_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # The library part it is (v103), from adding it or `items/save-parts`; NULL = none, or the part is gone (`part_library.remove` clears
    # it). Plain int like group_id: SQLite can't drop a foreign-key column, which a rollback has to.
    library_part_id: Mapped[Optional[PartId]] = mapped_column(Integer, nullable=True)
    # Failed parts held for a person after failing on `part_retry_limit` different printers (BIZ-364): Reprint or Drop.
    quantity_held: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Filament requirement spec — "any" means no constraint
    filament_type: Mapped[str] = mapped_column(String(50), default="any")
    filament_color: Mapped[str] = mapped_column(String(20), default="any")
    # The filament ask as a tuple (spec 2026-10-19-filament-matching): NULL = undefined (matches anything). `ask_subtype` "any" is
    # a real value (the subtype wildcard), never "undefined". The legacy filament_type/filament_color columns are history only.
    ask_manufacturer: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    ask_type: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ask_subtype: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ask_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    filament_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    material_provider: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    material_ref: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    # Legacy OrcaSlicer fields kept for backward compat with pre-v005 rows
    color_hex: Mapped[str] = mapped_column(String(7), default="#FFFFFF")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # The print group this item belongs to (BIZ-360); NULL only transiently (an item is always put in the Default Group). Plain
    # integer, no FK (like job_printer_configs.model_target_id): SQLite can't DROP a column a foreign key names, and deleting a
    # group moves its items to the Default Group explicitly.
    group_id: Mapped[Optional[GroupId]] = mapped_column(Integer, nullable=True, index=True)


class PartSize(Base):
    """A part's measured size (BIZ-363 Review fit check), keyed like a waiver: file content hash · kind · source ref, so a changed
    file is measured again. One instance of an object, a plate as authored, an STL's extents."""
    __tablename__ = "part_sizes"
    part_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    size_x_mm: Mapped[float] = mapped_column(Float)
    size_y_mm: Mapped[float] = mapped_column(Float)
    size_z_mm: Mapped[float] = mapped_column(Float)
    measured_at: Mapped[str] = mapped_column(String(40))


class PartWaiver(Base):
    """A printer waived for a part after failing it `waive_after` times (BIZ-365). `part_key` names the part itself (file content
    hash + item kind + plate/object), so the waiver holds in every project. Cleared only by a person."""
    __tablename__ = "part_waivers"
    __table_args__ = (UniqueConstraint("printer_id", "part_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[PrinterId] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), index=True)
    part_key: Mapped[str] = mapped_column(String(160))
    file_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)       # for display; the key is what matches
    failures: Mapped[int] = mapped_column(Integer, default=0)
    last_failure_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32))
    # Set when a person cleared it: the waiver is inactive, and only failures after this count toward waiving again.
    cleared_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


class ProjectGroup(Base):
    printer_preference: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    """An ordered print group of a project (BIZ-360): which printers take its jobs (`targets`), the bed envelope it packs for, and
    the colour rule. Exactly one per project is the Default Group (renamable, never deleted; new items land in it)."""
    __tablename__ = "project_groups"
    __table_args__ = (Index("ux_project_groups_one_default", "project_id", unique=True, sqlite_where=text("is_default = 1")),)

    id: Mapped[GroupId] = mapped_column(primary_key=True)
    project_id: Mapped[ProjectId] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    strategy: Mapped[str] = mapped_column(String(20), default="fixed", server_default="fixed")   # "fixed" (now) | "pool" (BIZ-362)
    # Fixed-bed envelope in mm; NULL = auto (the smallest bed among the printers the targets cover).
    envelope_x: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    envelope_y: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Colour rule: different single colours may share a plate (toolchangers / forced swaps). Stored; packing honours it with BIZ-356.
    mix_colours: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # BIZ-362 pools: at most this many parts per claimed plate (NULL = as many as fit), and the pool's place in the queue (set at
    # generate; NULL = not queued).
    max_parts: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    queue_position: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Process intent for future generated/claimed jobs, copied into each job at creation.
    overrides: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)


class ProjectGroupTarget(Base):
    overrides: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    filament_profile: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    filament_map: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)
    """One eligibility entry of a group: `target_key` is the shared selection key (`<printer id>`, `model:<uuid>`, `any`) and
    `process_profile` the process preset its jobs slice with ("" = the printer's own default, BIZ-358)."""
    __tablename__ = "project_group_targets"
    __table_args__ = (UniqueConstraint("group_id", "target_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[GroupId] = mapped_column(ForeignKey("project_groups.id", ondelete="CASCADE"), index=True)
    target_key: Mapped[str] = mapped_column(String(64))
    process_profile: Mapped[str] = mapped_column(String(512), default="", server_default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class WebhookConfig(Base):
    __tablename__ = "webhook_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    secret: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    events: Mapped[list[Any]] = mapped_column(JSON, default=list)


class NotificationConfig(Base):
    __tablename__ = "notification_config"

    id: Mapped[int] = mapped_column(primary_key=True)

    ntfy_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    ntfy_server_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    ntfy_topic: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    ntfy_priority: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    ntfy_events: Mapped[list[Any]] = mapped_column(JSON, default=list)

    discord_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    discord_webhook_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    discord_events: Mapped[list[Any]] = mapped_column(JSON, default=list)

    email_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    email_host: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    email_port: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    email_username: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    email_password: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    email_from_addr: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    email_to_addrs: Mapped[list[Any]] = mapped_column(JSON, default=list)
    email_events: Mapped[list[Any]] = mapped_column(JSON, default=list)


class ProjectLink(Base):
    __tablename__ = "project_links"
    __table_args__ = (
        Index("ix_project_links_project_id", "project_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[ProjectId] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(String(2048))
    label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[str] = mapped_column(String(32), default="")


PAYMENT_METHODS = ("cash", "card", "bank_transfer", "check", "other")


class ProjectPayment(Base):
    """One payment received against a project. Once a project has any, its `amount_paid` and
    `payment_status` are derived from these rows (see services/payments.py)."""
    __tablename__ = "project_payments"

    id: Mapped[PaymentId] = mapped_column(primary_key=True)
    project_id: Mapped[ProjectId] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    amount: Mapped[float] = mapped_column(Float)
    received_on: Mapped[str] = mapped_column(String(10))  # YYYY-MM-DD — the day the money arrived
    method: Mapped[str] = mapped_column(String(20), default="other", server_default="other")
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), default="")


class ProjectLabor(Base):
    """Time spent on a project that isn't machine time (setup, post-processing, assembly, packing)."""
    __tablename__ = "project_labor"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[ProjectId] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    minutes: Mapped[int] = mapped_column(Integer)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    logged_on: Mapped[str] = mapped_column(String(10))  # YYYY-MM-DD
    created_at: Mapped[str] = mapped_column(String(32), default="")


class ProjectPart(Base):
    """A non-3D-printed part (bought/off-the-shelf hardware) needed to complete a project's
    assembly, e.g. "3mm magnet" x5. `allocated` is a manual yes/no flag set by the user."""
    __tablename__ = "project_parts"
    __table_args__ = (
        Index("ix_project_parts_project_id", "project_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[ProjectId] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(255))
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    allocated: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[str] = mapped_column(String(32), default="")
    # Cost of one unit (bought-in hardware); the project's parts expense is quantity × unit_cost.
    unit_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # The library part it is (v103, plain int as on project_items). A printed one is here because it had no file to print when it was brought in.
    library_part_id: Mapped[Optional[PartId]] = mapped_column(Integer, nullable=True)


class JobItemFailure(Base):
    __tablename__ = "job_item_failures"
    __table_args__ = (
        Index("ix_job_item_failures_job_id", "job_id"),
        Index("ix_job_item_failures_project_item_id", "project_item_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobId] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    project_item_id: Mapped[ProjectItemId] = mapped_column(ForeignKey("project_items.id", ondelete="CASCADE"))
    quantity_failed: Mapped[int] = mapped_column(Integer)
    quantity_on_plate: Mapped[int] = mapped_column(Integer)
    # BIZ-364 failure log: the printer it printed on (plain int: a deleted printer keeps its history), when it was reported, and
    # what happened to the failed parts: "requeued" | "held" | "reprinted" | "dropped" | "moved" (NULL = a plain outcome review).
    printer_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    resolution: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # GH #227: failed quantity recorded as "requeued" but not yet repacked (0 once its replacement jobs are queued or it is
    # held). Committed with the results; each repacked pack decrements it in the transaction that queues the pack's jobs.
    requeue_pending: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # BIZ-404: parts marked "did not print" at closeout. Requeued like failures but never counted as one (retry limit,
    # waivers and the failure log all filter on quantity_failed).
    quantity_not_printed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # BIZ-353: the project held parts were moved to ("Create project from held parts"); resolution "moved". No FK: history stays.
    moved_to_project_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class MaintenanceItem(Base):
    __tablename__ = "maintenance_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    scope: Mapped[str] = mapped_column(String(20), default="general")  # "general" | "model"
    machine_vendor: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    machine_model: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))
    # BIZ-413: once overdue past a trigger's `hold_after`, the printer claims no queue work (False = it only warns).
    can_hold: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class MaintenanceTrigger(Base):
    __tablename__ = "maintenance_triggers"

    id: Mapped[int] = mapped_column(primary_key=True)
    maintenance_item_id: Mapped[int] = mapped_column(
        ForeignKey("maintenance_items.id", ondelete="CASCADE")
    )
    trigger_type: Mapped[str] = mapped_column(String(20))  # "calendar" | "job_time" | "job_count"
    amount: Mapped[float] = mapped_column(Float)
    unit: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # calendar only
    # BIZ-413: how far past due (in this trigger's own unit) before a `can_hold` item holds the printer; None = at once.
    hold_after: Mapped[Optional[float]] = mapped_column(Float, nullable=True)


class PrinterMaintenanceState(Base):
    __tablename__ = "printer_maintenance_state"
    __table_args__ = (UniqueConstraint("printer_id", "maintenance_item_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[PrinterId] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"))
    maintenance_item_id: Mapped[int] = mapped_column(
        ForeignKey("maintenance_items.id", ondelete="CASCADE")
    )
    last_done_at: Mapped[str] = mapped_column(String(32))
    baseline_job_count: Mapped[int] = mapped_column(Integer, default=0)
    baseline_print_seconds: Mapped[int] = mapped_column(Integer, default=0)
    snoozed_until: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)   # BIZ-413: hold lifted until then


class MaintenanceHistory(Base):
    """BIZ-413: one row per mark-done, so past services are kept (the state row only holds the latest)."""
    __tablename__ = "maintenance_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[PrinterId] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"))
    maintenance_item_id: Mapped[int] = mapped_column(ForeignKey("maintenance_items.id", ondelete="CASCADE"))
    done_at: Mapped[str] = mapped_column(String(40))
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    print_seconds: Mapped[int] = mapped_column(Integer, default=0)
    job_count: Mapped[int] = mapped_column(Integer, default=0)


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        Index("ix_api_keys_customer_id", "customer_id"),
        UniqueConstraint("key_prefix", name="uq_api_keys_prefix"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    key_prefix: Mapped[str] = mapped_column(String(16), index=True)
    key_hash: Mapped[str] = mapped_column(String(64))  # sha256 hex digest, 64 chars
    scopes: Mapped[list[Any]] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(String(32))
    last_used_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    revoked_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    expires_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Set for customer login sessions; NULL for staff/integration API keys.
    customer_id: Mapped[Optional[CustomerId]] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE"), nullable=True
    )
    # True for admin login sessions: hidden from the key list, revoked on admin password change.
    admin_session: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class AdminAccount(Base):
    """Singleton (id=1), created on first boot with no password. See docs/agent/conventions.md."""
    __tablename__ = "admin_account"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), default="admin")
    password_hash: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    allow_local_login: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    recovery_code_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    recovery_code_expires_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    recovery_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class PrinterAlarm(Base):
    """One problem a printer reported (Bambu HMS, Klipper shutdown, SDCP error number…). A row is *active* while
    the printer keeps reporting its `code`; it is resolved (not deleted) when the printer stops, so the table is
    the alarm history. `acknowledged_at` only silences it in the UI — it does not affect resolution."""
    __tablename__ = "printer_alarms"
    __table_args__ = (
        # One ACTIVE row per (printer, code): makes a racing double-insert fail loudly instead of duplicating.
        Index("ux_printer_alarms_active", "printer_id", "code", unique=True, sqlite_where=text("resolved_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[PrinterId] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(80))
    severity: Mapped[str] = mapped_column(String(10))            # info | warning | error | fatal
    message: Mapped[str] = mapped_column(Text)
    source: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)   # e.g. "hms", "klipper", "sdcp"
    help_url: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    first_seen: Mapped[str] = mapped_column(String(32))
    last_seen: Mapped[str] = mapped_column(String(32))
    resolved_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    acknowledged_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


class PluginConfig(Base):
    """Per-plugin settings, secrets (write-only through every API) and runtime state (health, last error)."""
    __tablename__ = "plugin_configs"

    plugin_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    secrets: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    state: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


class CapabilitySelection(Base):
    """Which plugin serves a capability. `explicit` = the user chose (including "None"); False = auto-selected because it was
    the only enabled provider. A provider is *active* iff the row names it AND it is enabled AND its requirements are met."""
    __tablename__ = "capability_selections"

    capability: Mapped[str] = mapped_column(String(96), primary_key=True)
    plugin_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    explicit: Mapped[bool] = mapped_column(Boolean, default=False)


class PluginSchemaVersion(Base):
    """Applied plugin-owned migrations (see plugins/migrations.py)."""
    __tablename__ = "plugin_schema_versions"

    plugin_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    applied_at: Mapped[str] = mapped_column(String(32), server_default=text("(strftime('%Y-%m-%dT%H:%M:%S', 'now'))"))


class InstalledPlugin(Base):
    """An installed (non-bundled) plugin package: `/data/plugins/<id>/<version>/`. Bundled plugins have no row.
    status: pending_restart | active | error | pending_removal (see plugins/installer.py)."""
    __tablename__ = "installed_plugins"

    plugin_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200), default="")
    publisher: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    source: Mapped[str] = mapped_column(String(16))                       # upload | github
    source_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    ref: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    subdir: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    commit_sha: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    archive_sha256: Mapped[str] = mapped_column(String(64))
    installed_at: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24))
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    previous_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


class AuditLog(Base):
    """Who did what to the instance itself (plugin install/upgrade/uninstall, restart). Append-only."""
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    at: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class InventoryConfig(Base):
    """Provider-agnostic inventory settings (singleton id=1). Low-stock keys are namespaced `"<provider>:<ref>"`."""
    __tablename__ = "inventory_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    deduct_on_complete: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    low_stock_default_g: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    low_stock_overrides: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)     # {"spoolman:3": 40.0}
    low_stock_alerted: Mapped[Optional[list[Any]]] = mapped_column(JSON, nullable=True)       # ["spoolman:7"]


class JobSpoolSnapshot(Base):
    """A spool's weight when a job started printing (the base for the absolute `pre - spent` write at completion).
    `source` = live | pending | cached | missing (missing: no starting weight could be obtained -> tracking suspends)."""
    __tablename__ = "job_spool_snapshots"
    __table_args__ = (UniqueConstraint("job_id", "attempt_id", "provider", "spool_ref", name="ux_job_spool_snapshots"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobId] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    # BIZ-366 v2: the physical print attempt (filament_usage_context.attempt_id); '' = written before attempts existed (v066).
    attempt_id: Mapped[str] = mapped_column(String(200), default="", server_default="")
    printer_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    provider: Mapped[str] = mapped_column(String(64))
    spool_ref: Mapped[str] = mapped_column(String(128))
    pre_weight_g: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(16))
    taken_at: Mapped[str] = mapped_column(String(32))


class InventoryPendingWrite(Base):
    """The deduction outbox: an ABSOLUTE `set remaining = target_g` for a spool, written in the completion transaction and
    flushed to the provider by the host (re-sending is harmless). status: pending -> applied | superseded | discarded, or
    `conflict` (BIZ-198: the provider's weight changed since `pre_weight_g`, so the write is held for the user to resolve)."""
    __tablename__ = "inventory_pending_writes"

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(64))
    spool_ref: Mapped[str] = mapped_column(String(128))
    target_g: Mapped[float] = mapped_column(Float)
    job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    printer_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(24))                      # queue | manual_complete
    created_at: Mapped[str] = mapped_column(String(32))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_attempt_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    pre_weight_g: Mapped[Optional[float]] = mapped_column(Float, nullable=True)         # the weight `target_g` was computed from
    attempt_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)       # the print attempt it settles (BIZ-366 v2)
    conflict_current_g: Mapped[Optional[float]] = mapped_column(Float, nullable=True)   # the provider's weight when a conflict was found

    __table_args__ = (
        Index("ix_inventory_pending_writes_job", "status", "job_id"),
        Index("ix_inventory_pending_writes_spool", "provider", "spool_ref", "status"),)


class InventorySpoolStatus(Base):
    """A spool whose usage tracking is suspended (its recorded weight is known to be wrong) until a user corrects it."""
    __tablename__ = "inventory_spool_status"

    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    spool_ref: Mapped[str] = mapped_column(String(128), primary_key=True)
    tracking: Mapped[str] = mapped_column(String(16), default="suspended")
    reason: Mapped[str] = mapped_column(Text)
    since: Mapped[str] = mapped_column(String(32))
    job_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class InventoryCache(Base):
    """Last-known list of a REMOTE provider's `spools` / `materials` (so reads survive an outage and a restart)."""
    __tablename__ = "inventory_cache"

    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)          # spools | materials
    payload: Mapped[list[Any]] = mapped_column(JSON)
    fetched_at: Mapped[str] = mapped_column(String(32))


class EventOutbox(Base):
    """A durable event (BIZ-249): the envelope, written in the publisher's own transaction. `dedup_key` is unique, so publishing
    the same logical event twice stores it once."""
    __tablename__ = "event_outbox"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[str] = mapped_column(String(32), unique=True)
    dedup_key: Mapped[Optional[str]] = mapped_column(String(255), unique=True, nullable=True)
    name: Mapped[str] = mapped_column(String(128))
    schema_version: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(64))
    occurred_at: Mapped[str] = mapped_column(String(32))
    envelope: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(32))


class EventDelivery(Base):
    """One subscriber's pending/finished delivery of one outbox event. status: pending -> delivered | dead (attempts exhausted;
    an operator can retry it). Unique per (event, subscriber), so a restart never creates a second delivery."""
    __tablename__ = "event_deliveries"

    id: Mapped[int] = mapped_column(primary_key=True)
    outbox_id: Mapped[int] = mapped_column(ForeignKey("event_outbox.id", ondelete="CASCADE"))
    subscriber: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_attempt_at: Mapped[str] = mapped_column(String(32))
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_attempt_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    delivered_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    __table_args__ = (UniqueConstraint("outbox_id", "subscriber", name="ux_event_deliveries"),
                      Index("ix_event_deliveries_due", "status", "next_attempt_at"))


class WebhookDestination(Base):
    """An outbound webhook endpoint (BIZ-172). Each has its own secret, event filter (empty = all events) and enabled flag.
    The legacy single webhook (`webhook_config`) was migrated to the destination named `default`."""
    __tablename__ = "webhook_destinations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    secret: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    events: Mapped[list[Any]] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))
    # Outcome of the most recent delivery (after its bounded retries), so a failing endpoint is visible.
    last_attempt_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_success_at: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_status: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class IdempotencyKey(Base):
    """A client's `Idempotency-Key` for a mutating request (BIZ-172). `in_progress` while the first request runs; `done` keeps its
    response so a retry gets the same answer instead of repeating the work. Keys are scoped to the endpoint and resource."""
    __tablename__ = "idempotency_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(160))
    key: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(12), default="in_progress", server_default="in_progress")   # in_progress | done | partial
    status_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    response: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32))
    # GH #246: the request that holds an in-progress claim (a takeover replaces it); only that request may finish it.
    claim_token: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    __table_args__ = (UniqueConstraint("scope", "key", name="ux_idempotency_scope_key"),)


class JobDetail(Base):
    """One detail field of a job, written by one origin (a plugin id or `core`). Names and values are not enforced; `status` is `ok` or
    `unsupported` (the source says it cannot provide the field for this job). Unique per (job, field, origin)."""
    __tablename__ = "job_details"
    __table_args__ = (UniqueConstraint("job_id", "field", "origin", name="ux_job_details"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[JobId] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    field: Mapped[str] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12), default="ok", server_default="ok")
    value: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[str] = mapped_column(String(32))


class LibraryCatalogEntry(Base):
    """Remote metadata is not an UploadedFile until its bytes are materialized locally."""
    __tablename__ = "library_catalog_entries"
    __table_args__ = (UniqueConstraint("provider_plugin_id", "source_file_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    provider_plugin_id: Mapped[str] = mapped_column(String(64), index=True)
    source_file_id: Mapped[str] = mapped_column(String(1024))
    source_url: Mapped[str] = mapped_column(String(2048), unique=True)
    descriptor: Mapped[dict[str, Any]] = mapped_column(JSON)
    last_seen_sweep: Mapped[str] = mapped_column(String(36))
    missing: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    updated_at: Mapped[str] = mapped_column(String(40))
    cached_file_id: Mapped[Optional[FileId]] = mapped_column(ForeignKey("uploaded_files.id", ondelete="SET NULL"), nullable=True)


class LibraryCatalogSyncLease(Base):
    __tablename__ = "library_catalog_sync_leases"
    provider_plugin_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner: Mapped[str] = mapped_column(String(36))
    expires_at: Mapped[float] = mapped_column(Float)


class LibrarySourceRevision(Base):
    """Immutable source attribution for a materialized local file revision."""
    __tablename__ = 'library_source_revisions'
    file_id: Mapped[FileId] = mapped_column(ForeignKey('uploaded_files.id', ondelete='CASCADE'), primary_key=True)
    entry_id: Mapped[str] = mapped_column(ForeignKey('library_catalog_entries.id', ondelete='CASCADE'), index=True)
    revision: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    descriptor: Mapped[dict[str, Any]] = mapped_column(JSON)
    downloaded_at: Mapped[str] = mapped_column(String(40))


class LibraryCatalogSchedule(Base):
    """Durable scheduling claim, shared across workers and retained while disabled."""
    __tablename__ = 'library_catalog_schedules'
    provider_plugin_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    next_due_at: Mapped[float] = mapped_column(Float)


class Timeblock(Base):
    """A recurring priority window (BIZ-402), fleet-wide: on each listed weekday (0 = Monday) from `start_time` to `end_time`
    ("HH:MM", server-local clock like quiet hours; end <= start wraps past midnight into the next day) the queue claims jobs
    estimated at `long_job_minutes` or more ahead of queue order. Short jobs are deprioritized, never blocked."""
    __tablename__ = "timeblocks"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    days: Mapped[list[Any]] = mapped_column(JSON)
    start_time: Mapped[str] = mapped_column(String(5))
    end_time: Mapped[str] = mapped_column(String(5))
    long_job_minutes: Mapped[int] = mapped_column(Integer, default=240, server_default="240")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    created_at: Mapped[str] = mapped_column(String(32))


class AvailabilitySchedule(Base):
    """A daily window (Themis timezone; end < start wraps midnight) in which assigned printers take queue work (BIZ-403). Its
    start/end are events that switch each assigned printer's queue processing on/off once (services/schedules.py)."""
    __tablename__ = "availability_schedules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    start_time: Mapped[str] = mapped_column(String(5))
    end_time: Mapped[str] = mapped_column(String(5))
    created_at: Mapped[str] = mapped_column(String(32))


class BackupConfig(Base):
    """BIZ-415: scheduled full backups (services/full_backup.py). One row, id=1."""
    __tablename__ = "backup_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    interval_hours: Mapped[int] = mapped_column(Integer, default=24, server_default="24")
    keep: Mapped[int] = mapped_column(Integer, default=7, server_default="7")
    folder: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)     # None = <data dir>/backups
    include_library: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    max_file_mb: Mapped[int] = mapped_column(Integer, default=0, server_default="0")   # library files over this are left out (0 = none)
    last_run_at: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
