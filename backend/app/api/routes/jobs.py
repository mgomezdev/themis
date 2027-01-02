from __future__ import annotations
import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Optional, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import require_scope
from ...database import get_session
from ...models import Customer, GcodeFile, Job, JobModelTarget, JobPrinterConfig, Order, Printer, PrinterModelRecord, Project, QueueConfig, SlicedVersion, UploadedFile
from ...services import dispatch_explainer, job_details, plate_counts, slice_cache, slice_overrides
from ...services.bed_requirement import MinBed
from ...services.slicer_intent import OverrideFields, PrinterPreference, validate_preference
from ...services import gcode_eligibility as eligibility
from ...services.library_scanner import file_kind, is_presliced_file
from ...services.library_store import get_library_store, with_local_path
from ...services.three_mf_parser import source_has_project_settings
from ...services import filament_matching, model_targets, scheduling, slicer_profiles
from ...services.queue_engine import effective_process_profile, queue_engine, _slot_for_config
from ...plugins.capabilities.filament_inventory import InvSpool
from ._filament_ask import AskFields, ask_columns, ask_out, type_labels
from ...services.inventory import read as inventory_read, refs as inventory_refs
from ...services.inventory.preflight import check_spool_sufficiency
from ...services.providers.contract import OverrideInspection, PlateEstimate
from ...services.providers.slicing import get_format_provider
from ...services.printer_manager import printer_manager
from ...enums import EstimateStatus, JobStatus
from ..schemas.jobs import (
    JobDetailFieldsOut, JobDetailsOut, JobDispatchOut, JobHistoryOut, JobListOut, JobOut, OverrideCheckOut, OverrideSettingOut,
)
from ...ids import CustomerId, FileId, JobId, OrderId, PrinterId, ProjectId
from collections.abc import Iterable

logger = logging.getLogger(__name__)

def _inspection_json(i: OverrideInspection) -> dict:
    """The check-overrides response body for an `OverrideInspection` DTO (keys unchanged: `from`/`to`, ...)."""
    out = {
        "has_embedded_settings": i.has_embedded_settings,
        "setting_changes": [{"key": c.key, "from": c.from_value, "to": c.to_value} for c in i.setting_changes],
        "slot_warning": ({"used_slots": i.slot_warning.used_slots, "printer_slots": i.slot_warning.printer_slots}
                         if i.slot_warning else None),
        "has_findings": i.has_findings,
    }
    if i.translations:    # BIZ-385: absent when the provider rewrote nothing (the response omits unset fields)
        out["translations"] = [{"key": t.key, "action": t.action, "from": t.from_value, "to_key": t.to_key, "to": t.to_value}
                               for t in i.translations]
    return out


def _clean_overrides(o: dict | None) -> dict | None:
    """Strip any key not in the curated allowlist, and any blank value (it would reach the slicer as ""), before storing."""
    return slice_overrides.clean(o)


# Statuses where a printer is physically working on the job and must be told to stop.
# Collaborators the modules imported at the bottom of this file call as `_jobs.<name>` rather than importing
# themselves: tests swap them out on THIS module, so this is the one place they are looked up.
_PATCH_POINTS = (queue_engine, printer_manager, get_format_provider)

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])

_CANCELLABLE_STATUSES = {JobStatus.QUEUED, JobStatus.BLOCKED, JobStatus.SLICING, JobStatus.SLICED, JobStatus.UPLOADING, JobStatus.PRINTING, JobStatus.PAUSED, JobStatus.FAILED}


class FilamentMapEntry(AskFields):
    """One model color: pinned to a tool slot (`tool_index`), or a tuple ask (`filament_*`) resolved against the printer's slots."""
    model_filament: int | None = Field(default=None, ge=1, le=filament_matching.MAX_MODEL_FILAMENTS)
    tool_index: int | None = Field(default=None, ge=0, le=255)
    filament_profile: str | None = Field(default=None,max_length=255)


class PrinterConfigInput(AskFields, OverrideFields):
    printer_id: PrinterId
    print_profile: str = ""   # OrcaSlicer process preset; not used for pre-sliced (.gcode / .gcode.3mf) jobs
    filament_profile: str | None = None
    tool_index: int | None = None
    filament_map: list[dict] | None = None

    @field_validator("filament_map")
    @classmethod
    def _validate_filament_map(cls, v: list[dict] | None) -> list[dict] | None:
        """Reject malformed entries (e.g. non-dict items, non-numeric tool_index, a type without a subtype)
        at creation time instead of letting them poison the queue engine later."""
        if v is None:
            return None
        entries = [FilamentMapEntry.model_validate(e).model_dump() for e in v]
        for entry in entries:
            if entry["filament_profile"] is None:
                entry.pop("filament_profile")
        return entries


class ModelTargetInput(AskFields, OverrideFields):
    """Eligible on *any* printer of the registry model `model_uuid` (BIZ-294); null = any printer at all (BIZ-357).
    No `tool_index` / slot-based `filament_map`: slot numbers differ from printer to printer."""
    model_uuid: str | None
    print_profile: str = ""
    filament_profile: str | None = None
    filament_map: list[dict] | None = None

    @field_validator("model_uuid")
    @classmethod
    def _model_uuid_set(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("model_uuid must not be blank")
        return v

    @field_validator("filament_map")
    @classmethod
    def _no_slot_pinning(cls, v: list[dict] | None) -> list[dict] | None:
        if v is None:
            return None
        entries = [FilamentMapEntry.model_validate(e).model_dump() for e in v]
        if any(e.get("tool_index") is not None for e in entries):
            raise ValueError("tool_index is printer-specific and can't be used with a make/model target")
        for entry in entries:
            if entry["filament_profile"] is None:
                entry.pop("filament_profile")
        return entries


async def _read_gcode_estimate(uploaded_file: UploadedFile | None, plate_number: int) -> PlateEstimate | None:
    """A pre-sliced job needs no background test-slice: its estimate is already in the file's header. None for a model file.
    Reads the file off the event loop; call it before the request's first write, so no write lock waits on the disk."""
    if uploaded_file is None or not is_presliced_file(uploaded_file):
        return None
    key = uploaded_file.relative_path
    return await asyncio.to_thread(
        with_local_path, get_library_store(), key, lambda path: get_format_provider().parse_estimates(path, plate_number),
        PlateEstimate(grams=None, seconds=None))


def _store_gcode_estimate(job: Job, est: PlateEstimate) -> None:
    grams, secs, per_extruder = est.grams, est.seconds, est.per_extruder_grams
    if grams is None and secs is None:
        job.estimate_status = None
        return
    job.estimate_status = EstimateStatus.DONE
    job.estimate_seconds = secs
    job.estimate_filament_grams = grams
    job.estimate_filament_breakdown = (
        [{"extruder_index": i, "filament_profile": None, "grams": g} for i, g in enumerate(per_extruder)]
        if per_extruder else None
    )
    job.estimate_preset_label = None


async def _check_gcode_printers(
    session: AsyncSession, uploaded_file: UploadedFile | None,
    configs: list[PrinterConfigInput], targets: list[ModelTargetInput],
) -> None:
    """A pre-sliced file can only go to a vendor that prints that format as-is: a raw .gcode not to one that only
    ingests a sliced archive (e.g. Bambu), a .gcode.3mf archive only to one that does (BIZ-190). Also refuses a
    duplicated printer config (one config per job+printer)."""
    seen: set[int] = set()
    for cfg in configs:
        if cfg.printer_id in seen:
            raise HTTPException(422, f"Printer {cfg.printer_id} is listed more than once")
        seen.add(cfg.printer_id)
    if uploaded_file is None or not is_presliced_file(uploaded_file):
        return
    filename = uploaded_file.original_filename
    if file_kind(filename) == "gcode_3mf":
        why = "only prints raw .gcode, not a sliced .gcode.3mf archive"
    else:
        why = "can't print a raw .gcode file — it needs a sliced 3MF"
    for cfg in configs:
        printer = await session.get(Printer, cfg.printer_id)
        if printer is not None and not model_targets.accepts_file(printer.printer_type, filename):
            raise HTTPException(422, f"{printer.name} {why}")
    for t in targets:
        matching = await model_targets.printers_of_target(session, t.model_uuid)
        if matching and not any(model_targets.accepts_file(p.printer_type, filename) for p in matching):
            label = await _target_label(session, t.model_uuid)
            raise HTTPException(422, f"No {label} printer can take this file: each one {why}")


async def _check_machine_eligibility(
    session: AsyncSession, uploaded_file: UploadedFile | None, configs: list[PrinterConfigInput],
    targets: list[ModelTargetInput], confirmed: bool,
) -> None:
    """Pre-sliced G-code only goes to printers whose model it is eligible for (BIZ-263). Every picked printer is judged on its
    own and the refusal names each one: 422 for an incompatible printer / one with no registered model, 409 when the file's
    eligibility is simply unknown and the user has not confirmed. A make/model target is refused when no printer on that
    machine preset could take the file."""
    if not is_presliced_file(uploaded_file):
        return
    refused: list[eligibility.Outcome] = []
    for cfg in configs:
        printer = await session.get(Printer, cfg.printer_id)
        if printer is None:
            continue
        outcome = await eligibility.evaluate(session, uploaded_file, printer, confirmed=confirmed)
        if not outcome.allowed:
            refused.append(outcome)
    for t in targets:
        matching = await model_targets.printers_of_target(session, t.model_uuid)
        outcomes = [await eligibility.evaluate(session, uploaded_file, p, confirmed=confirmed) for p in matching]
        if outcomes and not any(o.allowed for o in outcomes):
            label = await _target_label(session, t.model_uuid)
            refused.append(eligibility.Outcome(False, outcomes[0].code, f"No {label} printer can take this file: "
                                                                        f"{outcomes[0].message}"))
    if not refused:
        return
    unknown = all(o.code == "unknown_eligibility" for o in refused)
    raise HTTPException(409 if unknown else 422, "; ".join(o.message for o in refused))


async def _cached_version_of(session: AsyncSession, uploaded_file: UploadedFile | None) -> SlicedVersion | None:
    if uploaded_file is None:
        return None
    return (await session.execute(
        select(SlicedVersion).where(SlicedVersion.file_id == uploaded_file.id))).scalar_one_or_none()


async def _check_version_printers(
    session: AsyncSession, version: SlicedVersion | None,
    configs: list[PrinterConfigInput], targets: list[ModelTargetInput],
) -> None:
    """A cached version was sliced for one make/model: refuse printers/targets of any other (BIZ-193)."""
    if version is None:
        return
    for cfg in configs:
        printer = await session.get(Printer, cfg.printer_id)
        if printer is not None and (await slicer_profiles.resolve_for_printer(
            session, printer, version.provider_plugin_id or ...
        )).profile != version.machine_preset:
            raise HTTPException(422, f"{printer.name} isn't a {version.machine_preset} — this cached version was "
                                     "sliced for that printer model")
        if printer is not None:
            nozzle_problem = slice_cache.nozzle_compatibility_reason(version, printer)
            if nozzle_problem:
                raise HTTPException(422, nozzle_problem)
    for t in targets:
        if t.model_uuid is None:
            raise HTTPException(422, f"This cached version was sliced for {version.machine_preset}: pick that printer model, "
                                     "not Any printer")
        if version.machine_preset not in await slicer_profiles.profiles_of_model(session, t.model_uuid):
            label = await slicer_profiles.model_display_name(session, t.model_uuid)
            raise HTTPException(422, f"This cached version was sliced for {version.machine_preset}, not "
                                     f"{label}")


async def _target_label(session: AsyncSession, model_uuid: str | None) -> str | None:
    return "Any printer" if model_uuid is None else await slicer_profiles.model_display_name(session, model_uuid)


def _validate_targets(targets: list[ModelTargetInput]) -> None:
    seen: set[str | None] = set()
    for t in targets:
        if t.model_uuid in seen:
            raise HTTPException(422, "Any printer is listed more than once" if t.model_uuid is None
                                else f"Duplicate make/model target {t.model_uuid!r}")
        seen.add(t.model_uuid)


async def _require_known_models(session: AsyncSession, targets: list[ModelTargetInput]) -> None:
    for t in targets:
        if t.model_uuid is not None and await session.get(PrinterModelRecord, t.model_uuid) is None:
            raise HTTPException(422, f"Unknown printer model {t.model_uuid!r}")


def _add_targets(session: AsyncSession, job_id: JobId, targets: list[ModelTargetInput]) -> None:
    for t in targets:
        session.add(JobModelTarget(
            job_id=job_id,
            model_uuid=t.model_uuid,
            print_profile=t.print_profile,
            # Only a real preset: "any"/a bare type here would be sent to the slicer as a preset name. Left unset,
            # each printer's loaded slot supplies the preset.
            filament_profile=t.filament_profile or None,
            **ask_columns(t),
            filament_map=t.filament_map,
            overrides=t.overrides,
        ))


class OverrideCheckRequest(BaseModel):
    uploaded_file_id: FileId
    printer_id: PrinterId
    print_profile: str
    filament_profile: str | None = None
    filament_color: str | None = None
    # The job overrides the user has picked so far: the check compares the 3MF against what will really be sliced
    # (preset < printer overrides < the 3MF's own changes < these).
    overrides: dict | None = None


def _normalise_not_before(v: str | None) -> str | None:
    if v is None or v == "":
        return None
    try:
        return scheduling.parse_not_before(v)
    except ValueError:
        raise ValueError("not_before must be an ISO-8601 timestamp")


def _clean_name(value: str | None) -> str | None:
    """A job name as stored: trimmed, and blank = no name."""
    return (value or "").strip() or None


class JobCreate(BaseModel):
    # What to call the job; omitted or blank = the default "Plate N".
    name: str | None = Field(default=None, max_length=120)
    printer_preference: PrinterPreference | None = None
    min_bed_mm: MinBed | None = None
    uploaded_file_id: FileId
    plate_number: int = 1
    order_id: OrderId | None = None
    # Link to a project (customer or internal work). The job then takes the project's order grouping when the
    # project has one (else `order_id` stands). Not allowed while the project is still a draft.
    project_id: ProjectId | None = None
    # BIZ-423: a job without a project may name its customer. A project job always takes the project's customer (422 if both given).
    customer_id: CustomerId | None = None
    printer_configs: list[PrinterConfigInput] = []
    # Make/model eligibility ("any Bambu P1S"); at least one printer config or target is required.
    model_targets: list[ModelTargetInput] = []
    overrides: dict | None = None
    not_before: str | None = None
    # Every production slice is saved to the job history store (BIZ-441); this optional name labels the saved version.
    save_slice_name: str | None = Field(default=None, max_length=200)
    # Wait for a release if slicing returns a warning. Omitted = follow the project's setting (on without a project).
    hold_on_warning: bool | None = None
    # A pre-sliced file with no recorded machine eligibility (legacy) is refused until the user confirms it fits (BIZ-263).
    confirm_unknown_eligibility: bool = False

    @field_validator("not_before")
    @classmethod
    def _valid_not_before(cls, v: str | None) -> str | None:
        return _normalise_not_before(v)


async def _linkable_project(session: AsyncSession, project_id: ProjectId) -> Project:
    """The project a job may be attached to, or 404 / 409 (a draft project can't have jobs yet)."""
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(404, f"Project {project_id} not found")
    if project.stage == "draft":
        raise HTTPException(409, "Promote the project to planning before adding jobs")
    return project


def _to_dict(j: Job) -> dict:
    return {
        "id": j.id,
        "name": j.name,
        "uploaded_file_id": j.uploaded_file_id,
        "plate_number": j.plate_number,
        "project_plate_number": None,       # filled by plate_counts.add_places on the read routes
        "project_plate_count": None,
        "order_id": j.order_id,
        "project_id": j.project_id,
        "customer_id": j.customer_id,
        "assigned_printer_id": j.assigned_printer_id,
        "queue_position": j.queue_position,
        "status": j.status,
        "overrides": j.overrides,
        "min_bed_mm": j.min_bed_mm,
        "printer_preference": j.printer_preference,
        "planned_printer_id": j.planned_printer_id,
        "source_app": j.source_app,
        "send_id": j.send_id,
        "outcome": j.outcome,
        "project_item_quantities": json.loads(j.project_item_quantities) if j.project_item_quantities else None,
        "created_at": j.created_at,
        "updated_at": j.updated_at,
        "completed_at": j.completed_at,
        # Actual values (populated at production slice time)
        "actual_filament_grams": j.actual_filament_grams,
        "actual_seconds": j.actual_seconds,
        "printed_seconds": j.printed_seconds,
        "actual_filament_breakdown": j.actual_filament_breakdown,
        "deduction_skipped": j.deduction_skipped,
        "deduction_note": j.deduction_note,
        # Estimate values (populated after background test slice)
        "estimate_status": j.estimate_status,
        "estimate_seconds": j.estimate_seconds,
        "estimate_filament_grams": j.estimate_filament_grams,
        "estimate_filament_breakdown": j.estimate_filament_breakdown,
        "estimate_preset_label": j.estimate_preset_label,
        "filament_cost": j.filament_cost,
        "not_before": j.not_before,
        # Slicing cache (BIZ-191..193)
        "save_slice": bool(j.save_slice),
        "save_slice_name": j.save_slice_name,
        "allow_cached_slice": bool(j.allow_cached_slice),
        "sliced_version_id": j.sliced_version_id,
        "slice_cache_info": j.slice_cache_info,
        "slice_warnings": j.slice_warnings,
        "hold_on_warning": j.hold_on_warning,
        "warning_held": j.status == JobStatus.SLICED and bool(j.warning_held),
        "plate_closeout": j.plate_closeout,
        "print_record": j.print_record,
    }


async def _get_or_404(job_id: JobId, session: AsyncSession) -> Job:
    job = await session.get(Job, job_id)
    if job is None:
        raise HTTPException(404, f"Job {job_id} not found")
    return job


async def _next_queue_position(session: AsyncSession) -> float:
    result = await session.execute(
        select(func.max(Job.queue_position)).where(
            Job.status.not_in([JobStatus.COMPLETE, JobStatus.FAILED, JobStatus.CANCELLED])
        )
    )
    current_max = result.scalar()
    return (current_max or 0.0) + 1.0


async def _front_queue_position(session: AsyncSession) -> float:
    """Position just ahead of the current queue front (for re-queueing at the top)."""
    result = await session.execute(
        select(func.min(Job.queue_position)).where(
            Job.status.in_([JobStatus.QUEUED, JobStatus.BLOCKED])
        )
    )
    current_min = result.scalar()
    return (current_min or 1.0) - 1.0


@router.post(
    "",
    status_code=201,
    summary="Create job",
    response_model=JobOut,
    responses={
        404: {"description": "File, printer, or order not found"},
        422: {"description": "Neither printer_configs nor model_targets given, a bad or duplicate target/printer, a gcode file on a printer that can't take raw gcode, or a customer order"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def create_job(
    body: JobCreate,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Queue a new print job for a specific file plate. At least one printer config or make/model target
    (`model_targets`) is required. The job is added at the end of the queue and the engine is woken immediately."""
    # Validate file exists
    uploaded_file = await session.get(UploadedFile, body.uploaded_file_id)
    if uploaded_file is None:
        raise HTTPException(404, f"File {body.uploaded_file_id} not found")

    if not body.printer_configs and not body.model_targets:
        raise HTTPException(422, "printer_configs or model_targets must not be empty")
    _validate_targets(body.model_targets)
    await _require_known_models(session, body.model_targets)
    await validate_preference(session, body.printer_preference)
    if is_presliced_file(uploaded_file) and any(c.overrides for c in [*body.printer_configs,*body.model_targets]):
        raise HTTPException(422,"Target overrides cannot apply to pre-sliced G-code")

    for cfg in body.printer_configs:
        printer = await session.get(Printer, cfg.printer_id)
        if printer is None:
            raise HTTPException(404, f"Printer {cfg.printer_id} not found")
    await _check_gcode_printers(session, uploaded_file, body.printer_configs, body.model_targets)
    await _check_machine_eligibility(session, uploaded_file, body.printer_configs, body.model_targets,
                                     body.confirm_unknown_eligibility)
    version = await _cached_version_of(session, uploaded_file)
    await _check_version_printers(session, version, body.printer_configs, body.model_targets)
    # A pre-sliced archive prints exactly the plate asked for (Bambu is told `Metadata/plate_N.gcode`): a plate the
    # file doesn't have would only fail at print time, and failed is terminal.
    plates = [p.get("plate_number") for p in (uploaded_file.plates or [])]
    if is_presliced_file(uploaded_file) and plates and body.plate_number not in plates:
        raise HTTPException(422, f"Plate {body.plate_number} is not in this file (it has plate(s) "
                                 f"{', '.join(str(n) for n in plates)})")

    if body.order_id is not None:
        order = await session.get(Order, body.order_id)
        if order is None:
            raise HTTPException(404, f"Order {body.order_id} not found")
        if order.order_type == "customer":
            raise HTTPException(422, "Customer work is recorded as a project — link jobs to internal orders only")
    project = await _linkable_project(session, body.project_id) if body.project_id is not None else None
    if project is not None and body.customer_id is not None:
        raise HTTPException(422, "A project job takes the project's customer; leave customer_id out")
    if body.customer_id is not None and await session.get(Customer, body.customer_id) is None:
        raise HTTPException(404, f"Customer {body.customer_id} not found")
    now = datetime.now(timezone.utc).isoformat()
    gcode_estimate = await _read_gcode_estimate(uploaded_file, body.plate_number)
    pos = await _next_queue_position(session)

    job = Job(
        name=_clean_name(body.name),
        min_bed_mm=body.min_bed_mm.model_dump(exclude_none=True) if body.min_bed_mm else None,
        printer_preference=body.printer_preference.model_dump() if body.printer_preference else None,
        uploaded_file_id=body.uploaded_file_id,
        plate_number=body.plate_number,
        order_id=project.order_id if project is not None and project.order_id is not None else body.order_id,
        hold_on_warning=body.hold_on_warning,
        project_id=project.id if project is not None else None,
        customer_id=project.customer_id if project is not None else body.customer_id,
        # Slicing overrides mean nothing to pre-sliced gcode; they are dropped, not stored.
        overrides=None if is_presliced_file(uploaded_file) else _clean_overrides(body.overrides),
        queue_position=pos,
        status=JobStatus.QUEUED,
        not_before=body.not_before,
        save_slice=not is_presliced_file(uploaded_file),   # informational: every slice is saved (BIZ-441)
        save_slice_name=None if is_presliced_file(uploaded_file) else _clean_save_name(body.save_slice_name),
        eligibility_confirmed=bool(body.confirm_unknown_eligibility and is_presliced_file(uploaded_file)),
        created_at=now,
        updated_at=now,
    )
    if version is not None:   # printing a cached version picked by hand: always honoured, stale or not (BIZ-193)
        job.sliced_version_id = version.id
        job.slice_warnings = version.slice_warnings
        job.slice_cache_info = slice_cache.decision_info(
            "hit", reason="user_selected", cache_key=version.cache_key, version=version,
            cached_file_hash=uploaded_file.content_hash)
    session.add(job)
    await session.flush()
    if version is not None:
        slice_cache.log_event("hit_slice_skipped", job_id=job.id, reason="user_selected",
                              cache_key=version.cache_key, sliced_version_id=version.id,
                              cached_file_id=uploaded_file.id, cached_file_hash=uploaded_file.content_hash,
                              source_file_id=version.source_file_id)

    for cfg in body.printer_configs:
        config = JobPrinterConfig(
            job_id=job.id,
            printer_id=cfg.printer_id,
            print_profile=cfg.print_profile,
            filament_profile=cfg.filament_profile,
            **ask_columns(cfg),
            tool_index=cfg.tool_index,
            filament_map=cfg.filament_map,
            overrides=cfg.overrides,
        )
        session.add(config)

    _add_targets(session, job.id, body.model_targets)
    await session.flush()
    await model_targets.materialize_job(session, job.id)

    # The estimate goes in with the job, before the queue is woken: a claim must never race a second write to this row.
    if gcode_estimate is not None:
        _store_gcode_estimate(job, gcode_estimate)
    staged = bool(session.info.get("slicer_transaction"))
    queue_cfg = await session.get(QueueConfig, 1)
    estimate = gcode_estimate is None and not staged and queue_cfg is not None and queue_cfg.estimates_enabled
    if estimate:
        job.estimate_token = (job.estimate_token or 0) + 1
        job.estimate_status = EstimateStatus.PENDING
    await session.commit()
    await session.refresh(job)

    if not staged:
        queue_engine.wake()
    if estimate:
        queue_engine.spawn_estimate(job.id)

    return _to_dict(job)


@router.get("/override-settings", summary="Overridable slicer settings", response_model=list[OverrideSettingOut], dependencies=[Depends(require_scope("jobs:read"))])
async def override_settings() -> list[dict]:
    """The settings a job (or a printer) may override, in display order: `key`, `label`, `kind` ("bool" | "enum" | "text")
    and, for bool/enum, the accepted `options`. Precedence when slicing: job > the 3MF's own changes > printer."""
    return [{"key": c.key, "label": c.label, "kind": c.kind, "options": list(c.options)}
            for c in get_format_provider().curated_settings()]


@router.post(
    "/check-overrides",
    summary="Check embedded settings vs presets",
    response_model=OverrideCheckOut,
    response_model_exclude_unset=True,      # `error` is present only when the check could not run
    responses={
        404: {"description": "File or printer not found"},
    },
    dependencies=[Depends(require_scope("jobs:read"))],
)
async def check_overrides(
    body: OverrideCheckRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Flag settings baked into the uploaded 3MF that the chosen presets would
    change, so the New Job flow can warn before slicing replaces them."""
    uploaded_file = await session.get(UploadedFile, body.uploaded_file_id)
    if uploaded_file is None:
        raise HTTPException(404, f"File {body.uploaded_file_id} not found")
    printer = await session.get(Printer, body.printer_id)
    if printer is None:
        raise HTTPException(404, f"Printer {body.printer_id} not found")

    empty = {"has_findings": False, "setting_changes": [], "slot_warning": None}
    # Bare/geometry-only uploads carry no settings to lose.
    if not await asyncio.to_thread(with_local_path, get_library_store(), uploaded_file.relative_path,
                                   source_has_project_settings, False):
        return {**empty, "has_embedded_settings": False}
    machine_name = await slicer_profiles.machine_profile_for(session, printer)
    if not machine_name:
        return {**empty, "has_embedded_settings": True}

    # Resolve profile names to UUIDs via the Orca sidecar, then fetch the merged
    # project config. If the sidecar is unavailable or any required UUID is missing,
    # skip the diff rather than blocking job creation.
    from ...services.providers.slicing import SlicingProviderError, get_slicing_provider

    slicing = get_slicing_provider()
    if slicing is None:
        return {**empty, "has_embedded_settings": True, "error": "Override check requires Laminus sidecar"}

    from ...services import catalog_service
    try:
        catalog = await catalog_service.get_cached_catalog()
    except Exception as e:
        return {**empty, "has_embedded_settings": True, "error": f"Catalog unavailable: {e}"}

    machine_uuid = catalog.ref_for("machine", machine_name)
    process_name = effective_process_profile(body, printer)     # "" = the printer's default (BIZ-358)
    process_uuid = catalog.ref_for("process", process_name)
    if not machine_uuid or not process_uuid:
        return {**empty, "has_embedded_settings": True,
                "error": f"Profile not found in sidecar: machine={machine_name!r} process={process_name!r}"}

    # Filament content doesn't affect the curated (process) diff. If the named
    # filament isn't in the catalog, pick the first compatible one as a stand-in.
    filament_uuid = catalog.ref_for("filament", body.filament_profile or "")
    if not filament_uuid:
        compat = [f.ref for f in slicing.compatible_presets(catalog, machine_name, "filament")]
        filament_uuid = compat[0] if compat else next((f.ref for f in catalog.filaments if f.name and f.ref), None)
    if not filament_uuid:
        return {**empty, "has_embedded_settings": True, "error": "No filament profiles found in sidecar catalog"}

    try:
        config = await asyncio.get_running_loop().run_in_executor(
            None, slicing.merged_config, machine_uuid, process_uuid, [filament_uuid]
        )
    except SlicingProviderError as e:
        return {**empty, "has_embedded_settings": True, "error": str(e)}

    # What is really sliced: the preset with the printer's overrides, the 3MF's own changes (carried onto this preset) and
    # the job's overrides on top - so only settings that are actually lost or changed are flagged.
    config = {**config, **slice_overrides.effective(
        printer.slice_overrides, await slice_overrides.embedded_for(uploaded_file), _clean_overrides(body.overrides))}
    slots = len(printer.loaded_filaments or []) or 1
    inspection = await asyncio.to_thread(
        with_local_path, get_library_store(), uploaded_file.relative_path,
        lambda path: get_format_provider().inspect_overrides(path, config, slots), None)
    if inspection is None:   # removed since the check above
        return {**empty, "has_embedded_settings": False}
    return _inspection_json(inspection)


async def _names_by_id(session: AsyncSession, model: type[Any], ids: Iterable[int | None], column: Any = None) -> dict[int | None, str]:
    """`{id: name}` for the rows of `model` among `ids` (None/absent ids are skipped), in one query."""
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    name = model.name if column is None else column
    return {row_id: value for row_id, value in await session.execute(select(model.id, name).where(model.id.in_(wanted)))}


@router.get("", summary="List active jobs", response_model=list[JobListOut], response_model_exclude_unset=True,
            dependencies=[Depends(require_scope("jobs:read"))])
async def list_jobs(session: AsyncSession = Depends(get_session)) -> list[dict]:
    """All jobs ordered by queue position. Includes jobs in all statuses."""
    result = await session.execute(select(Job).order_by(Job.queue_position))
    jobs = result.scalars().all()

    job_ids = [j.id for j in jobs]
    targets_by_job = await model_targets.target_dicts_by_job(session, job_ids)
    # Two queries for the whole queue, not one per job plus one per printer config: this route is polled.
    configs_by_job: dict[int, list[JobPrinterConfig]] = {}
    for c in (await session.execute(
            select(JobPrinterConfig).where(JobPrinterConfig.job_id.in_(job_ids)).order_by(JobPrinterConfig.id))).scalars():
        configs_by_job.setdefault(c.job_id, []).append(c)
    printer_names = await _names_by_id(session, Printer, {c.printer_id for cs in configs_by_job.values() for c in cs})
    out = []
    for j in jobs:
        d = _to_dict(j)
        configs = configs_by_job.get(j.id, [])
        d["materials"] = type_labels(configs)
        d["eligible_printers"] = [{"id": c.printer_id, "name": printer_names[c.printer_id]}
                                  for c in configs if c.printer_id in printer_names]
        d["model_targets"] = targets_by_job[j.id]
        out.append(d)
    await plate_counts.add_places(session, jobs, out)
    return out


MAX_HISTORY = 1000


@router.get("/history", summary="List job history", response_model=list[JobHistoryOut], response_model_exclude_unset=True,
            dependencies=[Depends(require_scope("jobs:read"))])
async def list_history(
    status: str = "complete,cancelled,failed",
    project_id: Optional[int] = None,
    limit: int = Query(100, ge=1, le=MAX_HISTORY),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """Completed/cancelled/failed jobs enriched with file name, printer name, and project name.
    `status` is a comma-separated list; `project_id` filters to a single project."""
    statuses = [s.strip() for s in status.split(",") if s.strip()]
    q = select(Job).where(Job.status.in_(statuses))
    if project_id is not None:
        q = q.where(Job.project_id == project_id)
    q = q.order_by(Job.updated_at.desc()).limit(limit)
    jobs = (await session.execute(q)).scalars().all()

    # One lookup per table for the whole page (was three queries per job).
    file_names = await _names_by_id(session, UploadedFile, {j.uploaded_file_id for j in jobs}, UploadedFile.original_filename)
    printer_names = await _names_by_id(session, Printer, {j.assigned_printer_id for j in jobs})
    project_names = await _names_by_id(session, Project, {j.project_id for j in jobs})
    out = []
    for j in jobs:
        d = _to_dict(j)
        d["file_name"] = file_names.get(j.uploaded_file_id)
        d["printer_name"] = printer_names.get(j.assigned_printer_id)
        d["project_name"] = project_names.get(j.project_id)
        out.append(d)
    await plate_counts.add_places(session, jobs, out)
    return out


@router.get(
    "/{job_id}",
    summary="Get job",
    response_model=JobOut,
    responses={
        404: {"description": "Job not found"},
    },
    dependencies=[Depends(require_scope("jobs:read"))],
)
async def get_job(
    job_id: JobId,
    session: AsyncSession = Depends(get_session),
) -> dict:
    job = await _get_or_404(job_id, session)
    d = _to_dict(job)
    await plate_counts.add_places(session, [job], [d])
    return d


@router.get(
    "/{job_id}/dispatch",
    summary="Why each printer was or wasn't picked for a job",
    response_model=JobDispatchOut,
    responses={404: {"description": "Job not found"}},
    dependencies=[Depends(require_scope("jobs:read"))],
)
async def get_job_dispatch(job_id: JobId, session: AsyncSession = Depends(get_session)) -> dict:
    """BIZ-411: every printer with a pass, or the first rule that excludes it — from the same rules the queue dispatches by.
    `job_reason` is set when no printer looks at the job at all (not queued, project not queued, scheduled for later)."""
    return await dispatch_explainer.explain_job(queue_engine, session, await _get_or_404(job_id, session))


MAX_DETAIL_FIELDS = 50


@router.get(
    "/{job_id}/detail-fields",
    summary="Get generic job detail fields",
    response_model=JobDetailFieldsOut,
    responses={
        404: {"description": "Job not found"},
        422: {"description": "No field names, or more than 50"},
    },
    dependencies=[Depends(require_scope("jobs:read"))],
)
async def get_job_detail_fields(
    job_id: JobId,
    fields: str = Query(..., description="Comma-separated field names, e.g. `print_end_time,filament_usage`"),
    origin: Optional[str] = Query(None, description="Only the value written by this origin (a plugin id or `core`)"),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """The open-vocabulary details plugins wrote onto the job (debug/read-only). Each field answers `ok`, `unsupported`,
    `unavailable` or `unknown_field`; a bad name never fails the call. Distinct from `/{job_id}/details` (the job screen's shape)."""
    await _get_or_404(job_id, session)
    names = list(dict.fromkeys(f.strip() for f in fields.split(",") if f.strip()))
    if not names or len(names) > MAX_DETAIL_FIELDS:
        raise HTTPException(422, f"Give between 1 and {MAX_DETAIL_FIELDS} comma-separated field names")
    return {"job_id": job_id, "fields": await job_details.get_details_in(session, job_id, names, origin)}


@router.get(
    "/{job_id}/details",
    summary="Get job details",
    response_model=JobDetailsOut,
    response_model_exclude_unset=True,      # nested `overrides` of a target / printer config is absent when none
    responses={
        404: {"description": "Job not found"},
    },
    dependencies=[Depends(require_scope("jobs:read"))],
)
async def get_job_details(
    job_id: JobId,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Full job detail: file name, plate stats, per-printer slicing configs, assigned printer."""
    job = await _get_or_404(job_id, session)

    # File + plate metadata
    file_info = None
    plate_info = None
    uploaded_file = await session.get(UploadedFile, job.uploaded_file_id)
    if uploaded_file:
        file_info = {"id": uploaded_file.id, "original_filename": uploaded_file.original_filename}
        plate = next(
            (p for p in (uploaded_file.plates or []) if p.get("plate_number") == job.plate_number),
            None,
        )
        if plate:
            plate_info = {
                "estimated_time": plate.get("estimated_time"),
                "filament_g": plate.get("filament_g"),
                "thumbnail_path": plate.get("thumbnail_path"),
            }

    # Needed filament grams for the spool preflight check (job-level, reused for
    # every printer_configs row): the background test-slice estimate if we have
    # one, else the 3MF-parsed plate estimate.
    needed_g = job.estimate_filament_grams
    if needed_g is None and plate_info:
        needed_g = plate_info.get("filament_g")

    # Per-printer slicing configs
    result = await session.execute(
        select(JobPrinterConfig).where(JobPrinterConfig.job_id == job_id)
    )
    configs = result.scalars().all()
    printers = {p.id: p for p in (await session.execute(
        select(Printer).where(Printer.id.in_([c.printer_id for c in configs])))).scalars()}

    # Resolve each config's loaded-filament slot up front so we know whether a
    # inventory lookup is needed at all, and so we only ever fetch spools once.
    resolved: list[tuple[JobPrinterConfig, Printer | None, dict | None, filament_matching.Verdict]] = []
    spool_ids_needed: set[str] = set()
    conflicts_by_printer: dict[int, set[int]] = {}                  # one provider read per printer, not per config
    for cfg in configs:
        p = printers.get(cfg.printer_id)
        loaded = (p.loaded_filaments if p else None) or []
        if p and p.id not in conflicts_by_printer:
            conflicts_by_printer[p.id] = await filament_matching.conflicts_for(loaded)
        conflicts = conflicts_by_printer.get(p.id, set()) if p else set()
        fit = filament_matching.evaluate_for_printer(cfg, p, conflicts)          # why this printer does / does not match
        slot = _slot_for_config(cfg, loaded, conflicts) if p else None
        resolved.append((cfg, p, slot, fit))
        slot_ref = inventory_refs.slot_spool_ref(slot)
        if slot_ref is not None:
            spool_ids_needed.add(slot_ref)

    spools_by_id: dict[str, InvSpool] = {}
    if spool_ids_needed:
        spools_by_id = await inventory_read.spools_by_ref(f"job {job_id}")

    printer_configs = []
    for cfg, p, slot, fit in resolved:
        spool_warning = None
        slot_ref = inventory_refs.slot_spool_ref(slot)
        if slot_ref is not None:
            spool = spools_by_id.get(slot_ref)
            if spool is not None:
                spool_warning = check_spool_sufficiency(needed_g, spool)
        printer_configs.append({
            "printer_id": cfg.printer_id,
            "printer_name": p.name if p else f"Printer {cfg.printer_id}",
            "printer_type": p.printer_type if p else "unknown",
            "print_profile": cfg.print_profile,
            "filament_profile": cfg.filament_profile,
            **ask_out(cfg),
            "tool_index": cfg.tool_index,
            "filament_map": cfg.filament_map,
            **({"overrides":cfg.overrides} if cfg.overrides is not None else {}),
            "slice_failed": cfg.slice_failed,
            "slice_error": cfg.slice_error,
            # Does the printer's loaded filament satisfy the ask right now? `reasons` is one line per slot that does not.
            "filament_match": {"eligible": fit.eligible, "slots": [u.slot for u in fit.plan], "reasons": fit.reasons},
            "from_model_target": cfg.model_target_id is not None,
            "low_stock_warning": spool_warning,
        })

    # Assigned printer (if claimed)
    assigned_printer = None
    if job.assigned_printer_id:
        p = await session.get(Printer, job.assigned_printer_id)
        if p:
            assigned_printer = {"id": p.id, "name": p.name, "printer_type": p.printer_type}

    gcode_result = await session.execute(
        select(GcodeFile).where(GcodeFile.job_id == job_id).limit(1)
    )
    gcode_rec = gcode_result.scalar_one_or_none()

    base = _to_dict(job)
    await plate_counts.add_places(session, [job], [base])
    return {
        **base,
        "block_reason": job.block_reason,
        "unmatched_filaments": job.unmatched_filaments or {},
        "file": file_info,
        "plate": plate_info,
        "printer_configs": printer_configs,
        "model_targets": await model_targets.target_dicts(session, job_id),
        "assigned_printer": assigned_printer,
        "filament_grams_live": gcode_rec.filament_grams if gcode_rec else None,
        "estimated_seconds_live": gcode_rec.estimated_seconds if gcode_rec else None,
    }


# ---- the rest of the jobs routes ---------------------------------------------------------------
# Imported last: each module below registers its routes on `router` (so they match after the ones above, in this order)
# and uses the names defined above. Their names are re-exported here for existing importers.
from .job_actions import (  # noqa: E402,F401,I001
    CompleteManuallyBody,  # noqa: F401
    JobConfigsUpdate,  # noqa: F401
    JobCostPatch,  # noqa: F401
    JobProjectLink,  # noqa: F401
    JobSaveSlicePatch,  # noqa: F401
    JobSchedulePatch,  # noqa: F401
    OutcomeBody,  # noqa: F401
    OutcomeFailureItem,  # noqa: F401
    ReorderBody,  # noqa: F401
    VerifySliceBody,  # noqa: F401
    _MANUAL_COMPLETE_TERMINAL_STATUSES,  # noqa: F401
    _REORDERABLE_STATUSES,  # noqa: F401
    _TERMINAL_STATUSES,  # noqa: F401
    _build_slice_request,  # noqa: F401
    _clean_save_name,  # noqa: F401
    _manual_complete_in_flight,  # noqa: F401
    _now,  # noqa: F401
    cancel_job,  # noqa: F401
    complete_job_manually,  # noqa: F401
    get_slice_failures,  # noqa: F401
    mark_job_outcome,  # noqa: F401
    reorder_job,  # noqa: F401
    set_job_cost,  # noqa: F401
    set_job_project,  # noqa: F401
    set_job_save_slice,  # noqa: F401
    set_job_schedule,  # noqa: F401
    unblock_job,  # noqa: F401
    update_job_configs,  # noqa: F401
    verify_slice,  # noqa: F401
)
