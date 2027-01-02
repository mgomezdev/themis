"""What an operator does to an existing job: cancel, edit its printers, unblock, reorder, verify-slice, complete manually, schedule, link to a project, save its slice, set cost, report an outcome.

Part of the `jobs` routes: registered on the same `router` and imported at the bottom of jobs.py.
What tests replace on that module (_manual_complete_in_flight, get_format_provider, printer_manager, queue_engine) is read as `_jobs.<name>` at call time, so one patch
point covers every jobs route.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
from datetime import datetime, timezone
from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import require_scope
from ...database import get_session
from ...models import GcodeFile, Job, JobItemFailure, JobModelTarget, JobPrinterConfig, Order, Printer, PrinterModelRecord, Project, ProjectItem, QueueConfig, UploadedFile
from ...services import completion_events, job_details, print_snapshot, print_start, slice_saver
from ...eventing.hub import hub as event_hub
from ...services.bed_requirement import MinBed
from ...services.library_scanner import is_presliced_file
from ...services.local_files import remove_files
from ...services.slicer_intent import PrinterPreference
from ...services import filament_matching, model_targets, planned_printer, slicer_profiles
from ...services.queue_engine import _slice_params, build_slice_request
from ...services.slicer_service import SliceError, SliceRequest
from ._filament_ask import ask_columns, ask_out

from . import jobs as _jobs
from .jobs import (  # noqa: I001
    ModelTargetInput,
    JobCreate,
    PrinterConfigInput,
    _CANCELLABLE_STATUSES,
    _add_targets,
    _read_gcode_estimate,
    _store_gcode_estimate,
    _cached_version_of,
    _check_gcode_printers,
    _check_machine_eligibility,
    _check_version_printers,
    _clean_name,
    _clean_overrides,
    _front_queue_position,
    _get_or_404,
    _linkable_project,
    _normalise_not_before,
    _require_known_models,
    _to_dict,
    _validate_targets,
    create_job,
    logger,
    router,
)
from ...enums import EstimateStatus, JobStatus
from ..schemas.closeout import ObjectMark, PlateResultsOut
from ..schemas.jobs import JobOut, JobOutcomeOut, JobResultsOut, SliceFailureOut, VerifySliceOut
from ...ids import JobId, PrinterId, ProjectId, ProjectItemId


@router.post(
    "/{job_id}/cancel",
    summary="Cancel job",
    response_model=JobOut,
    responses={
        404: {"description": "Job not found"},
        422: {"description": "Job is in a non-cancellable status"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def cancel_job(
    job_id: JobId,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Cancel a queued, printing, paused, slicing, or failed job. If a printer is
    physically running the job it receives a stop command. A parked gcode file is deleted."""
    job = await _get_or_404(job_id, session)
    if job.status not in _CANCELLABLE_STATUSES:
        raise HTTPException(422, f"Job in status {job.status!r} cannot be cancelled")

    # If a printer is physically running this job, tell it to stop and free it.
    stop_printer_id = (
        job.assigned_printer_id
        if job.status in (JobStatus.PRINTING, JobStatus.PAUSED) else None
    )
    # A slicing or uploading job only holds a claim: its printer may be running another job until this one's start is sent.
    claimed_printer_id = (
        job.assigned_printer_id
        if job.status in (JobStatus.SLICING, JobStatus.UPLOADING) else None
    )
    # "sliced" jobs have a parked gcode file on disk; clean it up (the file only once the row is gone for good).
    parked_gcode: str | None = None
    if job.status == JobStatus.SLICED:
        gcode_row = (await session.execute(
            select(GcodeFile).where(GcodeFile.job_id == job_id)
        )).scalar_one_or_none()
        if gcode_row is not None:
            parked_gcode = gcode_row.path
            await session.delete(gcode_row)

    if getattr(job, "estimate_status", None) == EstimateStatus.PENDING:
        job.estimate_status = None
    if job.status in (JobStatus.PRINTING, JobStatus.PAUSED):
        # A started print stopped mid-way still used filament: the attempt is settled from what the plugin reported (BIZ-366 v2).
        from ...services import completion_events
        printer = await session.get(Printer, job.assigned_printer_id) if job.assigned_printer_id is not None else None
        await completion_events.enqueue_attempt_ended(session, job.id, job.assigned_printer_id, result="cancelled",
                                                      loaded_filaments=printer.loaded_filaments if printer else None)
    job.status = JobStatus.CANCELLED
    job.completed_at = datetime.now(timezone.utc).isoformat()
    job.assigned_printer_id = None
    job.queue_position = None
    job.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()
    if parked_gcode is not None:
        await remove_files([parked_gcode])
    event_hub.wake()                             # deliver a `job.attempt_ended` written above
    _jobs.queue_engine.cancel_slice(job_id=job_id)     # a slice in flight stops at its next poll (BIZ-295)
    if claimed_printer_id is not None:
        # A start being sent holds this lock: wait for it. One not sent by now is refused, the job being cancelled.
        async with print_start.lock_for(claimed_printer_id):
            if job_id in _jobs.queue_engine.start_sent:
                stop_printer_id = claimed_printer_id
    await session.refresh(job)

    if stop_printer_id is not None:
        try:
            client = _jobs.printer_manager.get_client(stop_printer_id)
        except (KeyError, ValueError):
            client = None
        if client is not None and client.connected:
            # Cancelling a running job stops the printer — jobs:write alone grants hardware stop.
            # stop_print blocks on the websocket ack; don't stall the event loop.
            try:
                await asyncio.to_thread(client.stop_print)
            except Exception:  # best-effort — the job is already cancelled
                pass
    if stop_printer_id is not None or claimed_printer_id is not None:
        _jobs.queue_engine.wake()  # let the freed printer claim the next job once idle

    return _to_dict(job)


class JobConfigsUpdate(BaseModel):
    printer_configs: list[PrinterConfigInput] = []
    model_targets: list[ModelTargetInput] = []
    overrides: dict | None = None
    confirm_unknown_eligibility: bool | None = None     # None = keep the job's current confirmation


@router.patch(
    "/{job_id}/configs",
    summary="Update job configs",
    response_model=JobOut,
    responses={
        404: {"description": "Job or printer not found"},
        422: {"description": "Job is not in an editable status, or no printer_configs/model_targets given"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def update_job_configs(
    job_id: JobId,
    body: JobConfigsUpdate,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Replace printer configs for a queued/blocked/failed job and re-queue it."""
    _EDITABLE = {JobStatus.QUEUED, JobStatus.BLOCKED, JobStatus.FAILED}
    job = await _get_or_404(job_id, session)
    if job.status not in _EDITABLE:
        raise HTTPException(422, f"Job in status {job.status!r} cannot be edited")
    from ...services import print_results
    if print_results.final(job):           # requeueing it would print parts that are already being printed again
        raise HTTPException(409, "This plate was counted as failed when it was cleared: its parts are already being printed again")
    if not body.printer_configs and not body.model_targets:
        raise HTTPException(422, "printer_configs or model_targets must not be empty")
    _validate_targets(body.model_targets)
    await _require_known_models(session, body.model_targets)
    for cfg in body.printer_configs:
        if await session.get(Printer, cfg.printer_id) is None:
            raise HTTPException(404, f"Printer {cfg.printer_id} not found")
    edited_file = await session.get(UploadedFile, job.uploaded_file_id)
    if is_presliced_file(edited_file) and any(c.overrides for c in [*body.printer_configs,*body.model_targets]):
        raise HTTPException(422,"Target overrides cannot apply to pre-sliced G-code")
    await _check_gcode_printers(session, edited_file, body.printer_configs, body.model_targets)
    confirmed = job.eligibility_confirmed if body.confirm_unknown_eligibility is None else body.confirm_unknown_eligibility
    await _check_machine_eligibility(session, edited_file, body.printer_configs, body.model_targets, confirmed)
    job.eligibility_confirmed = bool(confirmed and is_presliced_file(edited_file))
    await _check_version_printers(
        session, await _cached_version_of(session, edited_file), body.printer_configs, body.model_targets)

    gcode_estimate = await _read_gcode_estimate(edited_file, job.plate_number)     # file I/O, before the first write
    # Configs first (they reference the targets), then the targets themselves.
    await session.execute(delete(JobPrinterConfig).where(JobPrinterConfig.job_id == job_id))
    await session.execute(delete(JobModelTarget).where(JobModelTarget.job_id == job_id))

    # Clear stale estimate fields
    job.estimate_status = None
    job.estimate_seconds = None
    job.estimate_filament_grams = None
    job.estimate_filament_breakdown = None
    job.estimate_preset_label = None

    for cfg in body.printer_configs:
        session.add(JobPrinterConfig(
            job_id=job_id,
            printer_id=cfg.printer_id,
            print_profile=cfg.print_profile,
            # Never null — legacy DBs have a NOT NULL constraint here. Blank = the matched slot's preset supplies it.
            filament_profile=cfg.filament_profile or "",
            **ask_columns(cfg),
            tool_index=cfg.tool_index,
            filament_map=cfg.filament_map,
            overrides=cfg.overrides,
            slice_failed=False,
            slice_error=None,
        ))
    _add_targets(session, job_id, body.model_targets)
    await session.flush()
    await model_targets.materialize_job(session, job_id)

    job.status = JobStatus.QUEUED
    job.block_reason = None
    job.unmatched_filaments = None
    job.assigned_printer_id = None
    uploaded_file = await session.get(UploadedFile, job.uploaded_file_id)
    gcode_job = is_presliced_file(uploaded_file)
    job.overrides = None if gcode_job else _clean_overrides(body.overrides)
    job.updated_at = datetime.now(timezone.utc).isoformat()
    # The estimate goes in with the requeue, before the queue is woken: a claim must never race a second write to this row.
    if gcode_estimate is not None:
        _store_gcode_estimate(job, gcode_estimate)
    queue_cfg = await session.get(QueueConfig, 1)
    estimate = not gcode_job and queue_cfg is not None and queue_cfg.estimates_enabled
    if estimate:
        job.estimate_token = (job.estimate_token or 0) + 1
        job.estimate_status = EstimateStatus.PENDING
    await session.commit()
    await session.refresh(job)
    _jobs.queue_engine.wake()
    if estimate:
        _jobs.queue_engine.spawn_estimate(job.id)

    return _to_dict(job)


@router.post(
    "/{job_id}/release-warning-hold",
    summary="Print a job held on a slicer warning",
    response_model=JobOut,
    responses={404: {"description": "Job not found"}, 409: {"description": "Job is not held on a warning"}},
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def release_warning_hold(job_id: JobId, session: AsyncSession = Depends(get_session)) -> dict:
    """Let a held job print the G-code it was sliced to (no re-slice)."""
    job = await _get_or_404(job_id, session)
    if job.status != JobStatus.SLICED or not job.warning_held:
        raise HTTPException(409, f"Job {job_id} is not held on a warning")
    job.warning_held = False
    job.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()
    await _jobs.queue_engine._broadcast_job(job_id)
    _jobs.queue_engine.wake()
    return _to_dict(job)


@router.post(
    "/{job_id}/unblock",
    summary="Unblock job",
    response_model=JobOut,
    responses={
        404: {"description": "Job not found"},
        422: {"description": "Job is not in blocked status"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def unblock_job(
    job_id: JobId,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Re-queue a blocked job at the top of the queue and wake the engine.

    Clears any prior slice-failure flags so the job is actually re-sliced — a
    config left with ``slice_failed`` would otherwise be re-blocked on the next
    claim with its stale error, never retrying."""
    job = await _get_or_404(job_id, session)
    if job.status != JobStatus.BLOCKED:
        raise HTTPException(422, f"Job {job_id} has status {job.status!r} — only blocked jobs can be unblocked")
    configs = await session.execute(
        select(JobPrinterConfig).where(JobPrinterConfig.job_id == job_id)
    )
    for cfg in configs.scalars().all():
        cfg.slice_failed = False
        cfg.slice_error = None
    job.status = JobStatus.QUEUED
    job.block_reason = None
    job.unmatched_filaments = None
    job.assigned_printer_id = None
    job.queue_position = await _front_queue_position(session)
    job.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()
    await session.refresh(job)
    _jobs.queue_engine.wake()
    return _to_dict(job)


_REORDERABLE_STATUSES = {JobStatus.QUEUED, JobStatus.BLOCKED}


class ReorderBody(BaseModel):
    action: str  # "promote" | "demote" | "front" | "back"


@router.post(
    "/{job_id}/reorder",
    summary="Reorder job in queue",
    response_model=JobOut,
    responses={
        404: {"description": "Job not found"},
        422: {"description": "Job is not in a reorderable status or action is invalid"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def reorder_job(
    job_id: JobId,
    body: ReorderBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Move a queued or blocked job within the queue.
    Actions: 'front', 'back', 'promote' (one step up), 'demote' (one step down)."""
    if body.action not in ("promote", "demote", "front", "back"):
        raise HTTPException(422, f"Invalid action {body.action!r}")

    job = await _get_or_404(job_id, session)
    if job.status not in _REORDERABLE_STATUSES:
        raise HTTPException(422, f"Job in status {job.status!r} cannot be reordered")

    # All queued/blocked jobs ordered by position
    result = await session.execute(
        select(Job)
        .where(Job.status.in_(list(_REORDERABLE_STATUSES)))
        .order_by(Job.queue_position)
    )
    ordered = result.scalars().all()
    idx = next((i for i, j in enumerate(ordered) if j.id == job_id), None)
    if idx is None:
        raise HTTPException(422, "Job not found in reorderable queue")

    positions = [j.queue_position or 0.0 for j in ordered]

    if body.action == "front":
        new_pos = (positions[0] or 1.0) - 1.0
    elif body.action == "back":
        new_pos = (positions[-1] or 1.0) + 1.0
    elif body.action == "promote":
        if idx == 0:
            new_pos = job.queue_position  # already at front, no-op
        elif idx == 1:
            new_pos = (positions[0] or 1.0) - 1.0
        else:
            new_pos = (positions[idx - 2] + positions[idx - 1]) / 2.0
    else:  # demote
        if idx == len(ordered) - 1:
            new_pos = job.queue_position  # already at back, no-op
        elif idx == len(ordered) - 2:
            new_pos = (positions[-1] or 1.0) + 1.0
        else:
            new_pos = (positions[idx + 1] + positions[idx + 2]) / 2.0

    job.queue_position = new_pos
    job.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()
    await session.refresh(job)
    _jobs.queue_engine.wake()
    return _to_dict(job)


class VerifySliceBody(BaseModel):
    printer_id: PrinterId


class CompleteManuallyBody(BaseModel):
    printer_id: PrinterId


def _build_slice_request(
    job: Job, config: JobPrinterConfig, printer: Printer, uploaded_file: UploadedFile, machine_preset: str | None,
    provider_id: str | None = None,
) -> SliceRequest:
    """Build the SliceRequest for a debug/manual slice of `job` against `printer`'s
    matched `config` - shared by verify-slice and complete-manually, both of which
    slice in an isolated directory and never touch the job's production gcode path."""
    fit = filament_matching.evaluate(config, printer.loaded_filaments)
    if not fit.eligible:
        raise HTTPException(422, f"{printer.name}: " + "; ".join(fit.reasons))
    params = _slice_params(job, config, printer, uploaded_file, machine_preset, fit.plan)
    client = _jobs.printer_manager._clients.get(printer.id)
    try:
        req, _ = build_slice_request(job.id, printer.id, job.plate_number, params, client, provider_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return req


@router.post(
    "/{job_id}/verify-slice",
    summary="Test-slice job",
    response_model=VerifySliceOut,
    responses={
        404: {"description": "Job, printer, file, or printer config not found"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def verify_slice(
    job_id: JobId,
    body: VerifySliceBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Test-slice without printing or modifying job state. Debug use only.
    Returns `{ok: true}` on success or `{ok: false, error: "..."}` on failure."""
    job = await _get_or_404(job_id, session)

    printer = await session.get(Printer, body.printer_id)
    if printer is None:
        raise HTTPException(404, f"Printer {body.printer_id} not found")

    cfg_result = await session.execute(
        select(JobPrinterConfig).where(
            JobPrinterConfig.job_id == job_id,
            JobPrinterConfig.printer_id == body.printer_id,
        )
    )
    config = cfg_result.scalar_one_or_none()
    if config is None:
        raise HTTPException(404, f"Job {job_id} has no config for printer {body.printer_id}")

    uploaded_file = await session.get(UploadedFile, job.uploaded_file_id)
    if uploaded_file is None:
        raise HTTPException(404, f"File {job.uploaded_file_id} not found")

    if is_presliced_file(uploaded_file):
        raise HTTPException(422, "This job prints a pre-sliced file; there is nothing to slice")

    resolution = await slicer_profiles.resolve_for_printer(session, printer, source_filename=uploaded_file.original_filename)
    if not resolution.profile:
        return {"ok": False, "error": resolution.reason or "Printer has no slicer machine profile"}

    req = _build_slice_request(job, config, printer, uploaded_file, resolution.profile, resolution.provider_id)

    # Isolated from the production gcode dir (<data_dir>/gcode/<job_id>) — slice()
    # unlinks *.gcode/*.gcode.3mf in its output dir before writing, which would
    # otherwise destroy a parked job's already-produced production artifact.
    output_dir = _jobs.queue_engine._slicer._data_dir / "gcode_verify" / str(job_id)
    try:
        # Routed through the same serialized _slice_queue as production/estimate
        # slices (lowest priority) rather than queue_engine._executor directly —
        # that pool is also what upload_file/start_print depend on, and a
        # debug-only test-slice can block for minutes.
        await session.commit()                     # give the connection back: the slice can take minutes
        await _jobs.queue_engine.run_verify_slice(req, output_dir)
        return {"ok": True, "error": None}
    except SliceError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        logger.exception("Unexpected error in verify-slice for job %s", job_id)
        return {"ok": False, "error": f"Unexpected error: {exc}"}
    finally:
        await asyncio.to_thread(shutil.rmtree, output_dir, ignore_errors=True)


_MANUAL_COMPLETE_TERMINAL_STATUSES = {JobStatus.COMPLETE, JobStatus.CANCELLED, JobStatus.FAILED}
_manual_complete_in_flight: set[int] = set()


@router.post(
    "/{job_id}/complete-manually",
    summary="Manually complete a job without printing it",
    response_model=JobOut,
    responses={
        404: {"description": "Job, printer, or printer config not found"},
        409: {"description": "Job is terminal, or already being manually completed"},
        422: {"description": "No OrcaSlicer machine preset on the printer, the job prints pre-sliced gcode, or the slice failed"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def complete_job_manually(
    job_id: JobId,
    body: CompleteManuallyBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Slice the job for the chosen printer - a real slice, in an isolated directory,
    never the job's production gcode path - and mark it complete without ever
    printing it or sending anything to the printer. For work that was already done
    physically: printed before Themis tracked it, printed manually, or a job
    Themis's own tracking is stuck on but which really did finish. Deducts inventory
    filament on success. Fires no webhooks or notifications either way - this is an
    out-of-band admin action, not a real completion or a real failure as far as
    integrations are concerned."""
    job = await _get_or_404(job_id, session)
    if job.status in _MANUAL_COMPLETE_TERMINAL_STATUSES:
        raise HTTPException(409, f"Job in status {job.status!r} is already terminal")

    printer = await session.get(Printer, body.printer_id)
    if printer is None:
        raise HTTPException(404, f"Printer {body.printer_id} not found")

    cfg_result = await session.execute(
        select(JobPrinterConfig).where(
            JobPrinterConfig.job_id == job_id,
            JobPrinterConfig.printer_id == body.printer_id,
        )
    )
    config = cfg_result.scalar_one_or_none()
    if config is None:
        raise HTTPException(404, f"Job {job_id} has no config for printer {body.printer_id}")

    uploaded_file = await session.get(UploadedFile, job.uploaded_file_id)
    if uploaded_file is None:
        raise HTTPException(404, f"File {job.uploaded_file_id} not found")

    if is_presliced_file(uploaded_file):
        raise HTTPException(422, "This job prints a pre-sliced file; there is nothing to slice")

    resolution = await slicer_profiles.resolve_for_printer(session, printer, source_filename=uploaded_file.original_filename)
    if not resolution.profile:
        raise HTTPException(422, resolution.reason or "Printer has no slicer machine profile")

    # No status/assigned_printer_id change before the slice: the job may genuinely be
    # printing/uploading, and clobbering either would orphan the live print from
    # _reconcile_printing_jobs. The in-flight set stops a double-click/second tab from
    # completing (and double-counting counters + inventory) the same job twice.
    if job_id in _jobs._manual_complete_in_flight:
        raise HTTPException(409, f"Job {job_id} is already being manually completed")
    req = _build_slice_request(job, config, printer, uploaded_file, resolution.profile, resolution.provider_id)   # may refuse (422)
    _jobs._manual_complete_in_flight.add(job_id)      # from here only the `finally` below releases it
    output_dir = _jobs.queue_engine._slicer._data_dir / "gcode_manual_complete" / str(job_id)
    try:
        await session.commit()                     # give the connection back: the slice can take minutes
        gcode_path = await _jobs.queue_engine.run_verify_slice(req, output_dir)
        # Parse before the `finally` cleanup below removes output_dir - the gcode
        # file must be read while it still exists.
        est = await asyncio.to_thread(_jobs.get_format_provider(req.provider_id).parse_estimates, gcode_path)
        grams, secs, extruder_grams = est.grams, est.seconds, est.per_extruder_grams
    except SliceError as exc:
        raise HTTPException(422, f"Slicing failed: {exc}")
    except Exception as exc:
        logger.exception("Unexpected error in complete-manually slice for job %s", job_id)
        raise HTTPException(422, f"Slicing failed: Unexpected error: {exc}")
    finally:
        _jobs._manual_complete_in_flight.discard(job_id)
        await asyncio.to_thread(shutil.rmtree, output_dir, ignore_errors=True)

    # Re-check after the (slow) slice: the job may have been cancelled or completed
    # by the queue engine / a real print finishing while we were slicing.
    await session.refresh(job)
    if job.status in _MANUAL_COMPLETE_TERMINAL_STATUSES:
        raise HTTPException(409, f"Job in status {job.status!r} is already terminal")
    job.assigned_printer_id = body.printer_id
    job.printed_on_printer_id = body.printer_id
    job.block_reason = None
    job.unmatched_filaments = None

    job.actual_filament_grams = grams
    job.actual_seconds = secs
    if extruder_grams is not None:
        job.actual_filament_breakdown = [
            {
                "extruder_index": i,
                "filament_profile": req.filament_presets[i] if i < len(req.filament_presets) else None,
                "grams": g,
            }
            for i, g in enumerate(extruder_grams)
        ]
    job.status = JobStatus.COMPLETE
    job.completed_at = datetime.now(timezone.utc).isoformat()
    job.outcome = None
    job.updated_at = datetime.now(timezone.utc).isoformat()

    printer.awaiting_plate_clear = True
    _jobs.printer_manager.set_awaiting_plate_clear(body.printer_id, True)

    # Wear counters and the spool deduction run from the durable `job.complete` event written in this transaction.
    await completion_events.enqueue_job_complete(session, job, body.printer_id, source="manual",
                                                 loaded_filaments=printer.loaded_filaments)

    await session.commit()
    await session.refresh(job)
    event_hub.wake()

    return _to_dict(job)


@router.get(
    "/{job_id}/slice-failures",
    summary="Get slice failures",
    response_model=list[SliceFailureOut],
    responses={
        404: {"description": "Job not found"},
    },
    dependencies=[Depends(require_scope("jobs:read"))],
)
async def get_slice_failures(
    job_id: JobId,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """Printer configs that failed slicing, with the error message for each."""
    await _get_or_404(job_id, session)
    result = await session.execute(
        select(JobPrinterConfig).where(
            JobPrinterConfig.job_id == job_id,
            JobPrinterConfig.slice_failed == True,  # noqa: E712
        )
    )
    return [
        {
            "printer_id": c.printer_id,
            "print_profile": c.print_profile,
            "filament_profile": c.filament_profile,
            "slice_error": c.slice_error,
        }
        for c in result.scalars().all()
    ]


class JobSchedulePatch(BaseModel):
    not_before: str | None = None

    @field_validator("not_before")
    @classmethod
    def _valid_not_before(cls, v: str | None) -> str | None:
        return _normalise_not_before(v)


@router.patch(
    "/{job_id}/schedule",
    summary="Set or clear a job's earliest start time",
    response_model=JobOut,
    responses={
        404: {"description": "Job not found"},
        409: {"description": "Job already started or finished"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def set_job_schedule(
    job_id: JobId,
    body: JobSchedulePatch,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Hold a queued/blocked job until `not_before` (UTC ISO; null clears it and releases the job now)."""
    job = await _get_or_404(job_id, session)
    if job.status not in (JobStatus.QUEUED, JobStatus.BLOCKED):
        raise HTTPException(409, f"Job is {job.status}; only queued or blocked jobs can be rescheduled")
    job.not_before = body.not_before
    job.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()
    await session.refresh(job)
    _jobs.queue_engine.wake()
    return _to_dict(job)


class JobPlannedPrinterPut(BaseModel):
    printer_id: PrinterId | None = None


@router.put(
    "/{job_id}/planned-printer",
    summary="Plan a queued job for one printer (fleet timeline)",
    response_model=JobOut,
    responses={
        404: {"description": "Job or printer not found"},
        409: {"description": "The job is no longer waiting in the queue"},
        422: {"description": "That printer can't take this job (the detail says why)"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def set_job_planned_printer(
    job_id: JobId,
    body: JobPlannedPrinterPut,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """BIZ-397: while the planned printer is eligible the queue gives the job only to it; null clears the plan."""
    job = await _get_or_404(job_id, session)
    if job.status not in (JobStatus.QUEUED, JobStatus.BLOCKED):
        raise HTTPException(409, f"Job is {job.status}; only a job still waiting in the queue can be moved")
    if body.printer_id is not None:
        printer = await session.get(Printer, body.printer_id)
        if printer is None:
            raise HTTPException(404, "Printer not found")
        reason = await planned_printer.ineligible_reason(session, job, printer)
        if reason:
            raise HTTPException(422, reason)
    job.planned_printer_id = body.printer_id
    job.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()
    await session.refresh(job)
    _jobs.queue_engine.wake()
    if getattr(_jobs.queue_engine, "_broadcast_cb", None):
        await _jobs.queue_engine._broadcast_job(job.id)      # open timelines refetch
    return _to_dict(job)


def _clean_save_name(name: str | None) -> str | None:
    return (name or "").strip() or None


class JobSaveSlicePatch(BaseModel):
    save_slice: bool
    name: str | None = Field(default=None, max_length=200)


_TERMINAL_STATUSES = (JobStatus.COMPLETE, JobStatus.FAILED, JobStatus.CANCELLED)


class JobProjectLink(BaseModel):
    project_id: ProjectId | None = None


@router.patch(
    "/{job_id}/project",
    summary="Link or unlink a job's project",
    response_model=JobOut,
    responses={
        404: {"description": "Job or project not found"},
        409: {"description": "The job already belongs to another project, or the project is still a draft"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def set_job_project(
    job_id: JobId,
    body: JobProjectLink,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Attach an existing job to a project (so it counts toward the project's progress and costs), or detach it
    with `project_id: null`. A job moves between projects only by being unlinked first. A project that has an
    order grouping replaces the job's own `order_id`; unlinking clears `order_id` only when it is that project's. While the project is not
    yet queued, the queue engine holds its queued/blocked jobs back (already sliced or running ones are unaffected)."""
    job = await _get_or_404(job_id, session)
    if body.project_id is None:
        current = await session.get(Project, job.project_id) if job.project_id is not None else None
        if current is not None and job.order_id is not None and job.order_id == current.order_id:
            job.order_id = None
        job.project_id = None   # the customer stays: the job was that customer's work (BIZ-423)
    else:
        project = await _linkable_project(session, body.project_id)
        if job.project_id is not None and job.project_id != project.id:
            raise HTTPException(409, f"Job {job_id} already belongs to project {job.project_id}; unlink it first")
        job.project_id = project.id
        job.customer_id = project.customer_id
        if project.order_id is not None:       # the project's grouping wins; a project without one keeps the job's own
            job.order_id = project.order_id
    job.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()
    await session.refresh(job)
    _jobs.queue_engine.wake()
    return _to_dict(job)


@router.patch(
    "/{job_id}/save-slice",
    summary="Save (or stop saving) a job's slice to the library",
    response_model=JobOut,
    responses={
        404: {"description": "Job not found"},
        409: {"description": "Job already finished (its slice is gone)"},
        422: {"description": "Job prints a pre-sliced file or a cached version — there is no new slice to save"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def set_job_save_slice(
    job_id: JobId,
    body: JobSaveSlicePatch,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Every production slice is saved to the job history store (BIZ-441); this names the version (`name`) and retries a
    save that failed (or never ran) when the job is already sliced. `save_slice: false` is accepted for older clients but
    saves are no longer optional; it never deletes a version already saved."""
    job = await _get_or_404(job_id, session)
    if job.status in _TERMINAL_STATUSES:
        raise HTTPException(409, f"Job is {job.status}; its slice is no longer available to save")
    if is_presliced_file(await session.get(UploadedFile, job.uploaded_file_id)):
        raise HTTPException(422, "This job prints a pre-sliced file; there is no new slice to save")
    if body.save_slice and job.sliced_version_id is not None:
        raise HTTPException(422, "This job prints a cached version; there is no new slice to save")
    last_save = (job.slice_cache_info or {}).get("save") or {}
    # Save now when no save has succeeded yet (it failed, or the job was sliced before saves were automatic).
    save_now = body.save_slice and last_save.get("outcome") not in ("saved", "duplicate")
    job.save_slice = body.save_slice
    job.save_slice_name = _clean_save_name(body.name) if body.save_slice else None
    job.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()

    gcode = (await session.execute(
        select(GcodeFile).where(GcodeFile.job_id == job_id).order_by(GcodeFile.id.desc()).limit(1)
    )).scalar_one_or_none() if save_now else None
    # Already sliced: save now (the engine only saves at slice time).
    if gcode is not None and os.path.exists(gcode.path):
        if gcode.slice_inputs:
            await slice_saver.save_slice_version(
                session, job_id=job_id, printer_id=gcode.printer_id, artifact_path=gcode.path,
                inputs=slice_saver.inputs_from_dict(gcode.slice_inputs))
        else:
            await slice_saver.save_slice_version(
                session, job_id=job_id, printer_id=gcode.printer_id, artifact_path=gcode.path, inputs=None,
                uncacheable_reason="this slice was made before its inputs were recorded; it can't be keyed")
    await session.refresh(job)
    return _to_dict(job)


class JobCostPatch(BaseModel):
    filament_cost: float | None = None

    @field_validator("filament_cost")
    @classmethod
    def _non_negative(cls, v: float | None) -> float | None:
        if v is not None and v < 0:
            raise ValueError("filament_cost must not be negative")
        return v


@router.patch(
    "/{job_id}/cost",
    summary="Set job filament cost",
    response_model=JobOut,
    responses={
        404: {"description": "Job not found"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def set_job_cost(
    job_id: JobId,
    body: JobCostPatch,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Record the cost of the filament used for this job, for profit/loss reporting."""
    job = await _get_or_404(job_id, session)
    job.filament_cost = body.filament_cost
    job.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()
    await session.refresh(job)
    return _to_dict(job)


class OutcomeFailureItem(BaseModel):
    project_item_id: ProjectItemId
    quantity_failed: int


class OutcomeBody(BaseModel):
    failures: list[OutcomeFailureItem] = []


class JobResultsBody(BaseModel):
    """The plate-map closeout (BIZ-404): `objects` that didn't succeed, or `whole_plate_failed`; or per part how many
    failed (`results`, kept for API callers). Anything not marked succeeded."""
    results: list[OutcomeFailureItem] = []
    objects: list[ObjectMark] = Field(default=[], max_length=10000)
    whole_plate_failed: bool = False


@router.post(
    "/{job_id}/results",
    summary="Report (or correct) what a finished project plate printed",
    response_model=JobResultsOut,
    response_model_exclude_unset=True,      # `requeue_errors` is present only when a repack failed
    responses={
        400: {"description": "Job has no project items"},
        404: {"description": "Job not found"},
        409: {"description": "Job has not finished, its results were already reported, or its parts are already being printed again"},
        422: {"description": "A listed project item is not on this plate"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def report_job_results(job_id: JobId, body: JobResultsBody, session: AsyncSession = Depends(get_session)) -> dict:
    """The same report as the plate-clear dialog, given later (History): for a plate still awaiting results, or to correct one
    that was assumed good when its plate was cleared without results. Failed parts are requeued in their print group or held,
    exactly as at plate clear. A plate that was assumed failed is final (its parts are already being printed again)."""
    from ...services import plate_closeout, print_results
    job = await _get_or_404(job_id, session)
    marks = "objects" in body.model_fields_set or body.whole_plate_failed     # `objects: []` is a closeout: nothing failed
    if job.status not in (JobStatus.COMPLETE, JobStatus.FAILED) or (job.project_id is None and not marks):
        raise HTTPException(409, f"Job {job_id} is not a finished project job")
    if job.project_item_quantities is None and marks:    # outside project processing: the marks are all there is to keep
        await plate_closeout.record(session, job, None, _marks(body), body.whole_plate_failed)
        await session.commit()
        return {"ok": True, "requeued_job_ids": [], "held": []}
    if await print_results.has_pending(session, job_id):   # GH #227: reported, but the repack was interrupted: finish it
        requeued = await print_results.requeue_reported(session, job)
        _jobs.queue_engine.wake()
        return {"ok": True, **requeued}
    if job.outcome == print_results.REVIEWED:       # reported already — or a test print, which is not a project result
        raise HTTPException(409, "This job's print results were already reported")
    printer_id = job.assigned_printer_id or job.printed_on_printer_id
    if marks:
        recorded = await plate_closeout.record(session, job, printer_id, _marks(body), body.whole_plate_failed)
        assert recorded is not None        # a project job: record_and_restore ran
    else:
        recorded = await print_results.record_and_restore(
            session, job, printer_id, {r.project_item_id: r.quantity_failed for r in body.results})
    await session.commit()                 # the results are in before any repacking
    requeued = await print_results.requeue_reported(session, job)
    _jobs.queue_engine.wake()
    return {"ok": True, **requeued, "held": recorded["held"] + requeued["held"]}


def _marks(body: JobResultsBody) -> list:
    from ...services.plate_closeout import Mark
    return [Mark(m.label, m.state, m.project_item_id) for m in body.objects]


@router.get(
    "/{job_id}/plate-results",
    summary="What the closeout dialog needs about a finished job: its parts and its plate map (BIZ-404)",
    response_model=PlateResultsOut,
    responses={404: {"description": "Job not found"}, 409: {"description": "Job has not finished"}},
    dependencies=[Depends(require_scope("jobs:read"))],
)
async def job_plate_results(job_id: JobId, session: AsyncSession = Depends(get_session)) -> dict:
    """The same shape as the printer's `GET /printers/{id}/plate-results`, for a report given later (History)."""
    from ...services import plate_closeout
    job = await _get_or_404(job_id, session)
    if job.status not in (JobStatus.COMPLETE, JobStatus.FAILED):
        raise HTTPException(409, f"Job {job_id} has not finished")
    return await plate_closeout.describe(session, job)


@router.get(
    "/{job_id}/closeout/snapshot",
    summary="The plate snapshot saved when this job's closeout recorded a failure (BIZ-404)",
    response_class=Response,
    responses={200: {"content": {"image/svg+xml": {}}, "description": "An SVG of the plate, coloured by closeout state"},
               404: {"description": "Job not found, or no snapshot was saved for it"},
               409: {"description": "The saved snapshot no longer matches the hash recorded when it was saved"}},
    dependencies=[Depends(require_scope("jobs:read"))],
)
async def job_closeout_snapshot(job_id: JobId, session: AsyncSession = Depends(get_session)) -> Response:
    from ...services import plate_closeout
    job = await _get_or_404(job_id, session)
    try:
        svg = await asyncio.to_thread(plate_closeout.read_snapshot, job_id, job.plate_closeout)
    except plate_closeout.SnapshotDamaged:
        raise HTTPException(409, "This job's closeout snapshot was changed or damaged outside Themis since it was saved")
    if svg is None:
        raise HTTPException(404, "No closeout snapshot for this job")
    # Served as an image to <img>; opened directly it must not run anything (no script / external fetch in the SVG anyway).
    return Response(content=svg, media_type="image/svg+xml",
                    headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
                             "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@router.put(
    "/{job_id}/outcome",
    summary="Mark job outcome",
    response_model=JobOutcomeOut,
    responses={
        400: {"description": "Job has no project items to mark"},
        404: {"description": "Job not found"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def mark_job_outcome(
    job_id: JobId,
    body: OutcomeBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Record per-item pass/fail counts for a completed project job.
    Increments `quantity_completed` and `quantity_failed` on each ProjectItem.
    Calling again replaces the previous outcome (idempotent re-review)."""
    job = await _get_or_404(job_id, session)

    if job.project_item_quantities is None:
        raise HTTPException(400, "This job has no project items to mark")

    from ...services import print_results
    if print_results.final(job):
        raise HTTPException(409, "This plate was counted as failed when it was cleared: its parts are already being printed again")
    plate_quantities: dict[str, int] = json.loads(job.project_item_quantities)
    reported = (await session.execute(select(JobItemFailure.id).where(
        JobItemFailure.job_id == job_id, JobItemFailure.resolution.is_not(None)).limit(1))).first()
    if reported:      # BIZ-364: results reported at plate clear already requeued / held its failed parts
        raise HTTPException(409, "This job's print results were reported when its plate was cleared")

    # Reverse previous increments
    old_jifs = (await session.execute(
        select(JobItemFailure).where(JobItemFailure.job_id == job_id)
    )).scalars().all()

    for jif in old_jifs:
        pi = await session.get(ProjectItem, jif.project_item_id)
        if pi is not None:
            pi.quantity_failed = max(0, pi.quantity_failed - jif.quantity_failed)
            pi.quantity_completed = max(0, pi.quantity_completed - (jif.quantity_on_plate - jif.quantity_failed))

    # Delete existing failure records
    await session.execute(delete(JobItemFailure).where(JobItemFailure.job_id == job_id))

    # Parse new failures
    failures_in: dict[int, int] = {
        f.project_item_id: f.quantity_failed
        for f in body.failures
    }

    # Apply new increments
    new_failures: list[dict] = []
    for k, qty_on_plate in plate_quantities.items():
        item_id = int(k)
        qty_failed = max(0, min(failures_in.get(item_id, 0), qty_on_plate))
        qty_succeeded = qty_on_plate - qty_failed

        if qty_on_plate > 0:
            jif = JobItemFailure(
                job_id=job.id,
                project_item_id=item_id,
                quantity_failed=qty_failed,
                quantity_on_plate=qty_on_plate,
            )
            session.add(jif)

        pi = await session.get(ProjectItem, item_id)
        if pi is not None:
            pi.quantity_failed += qty_failed
            pi.quantity_completed += qty_succeeded

        new_failures.append({"project_item_id": item_id, "quantity_failed": qty_failed})

    job.outcome = "reviewed"
    job.updated_at = _now()
    await session.commit()
    await session.refresh(job)

    return {**_to_dict(job), "failures": new_failures}


class JobNamePatch(BaseModel):
    name: str | None = Field(max_length=120)


@router.patch(
    "/{job_id}/name",
    summary="Name a job",
    response_model=JobOut,
    responses={404: {"description": "Job not found"}},
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def set_job_name(job_id: JobId, body: JobNamePatch, session: AsyncSession = Depends(get_session)) -> dict:
    """Give a job a descriptive name, in any status; null or blank goes back to the default."""
    job = await _get_or_404(job_id, session)
    job.name = _clean_name(body.name)
    job.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()
    await session.refresh(job)
    return _to_dict(job)


_REPRINTABLE = {JobStatus.COMPLETE, JobStatus.CANCELLED, JobStatus.FAILED}


@router.post(
    "/{job_id}/reprint",
    status_code=201,
    summary="Reprint a finished job",
    response_model=JobOut,
    responses={
        404: {"description": "Job not found"},
        409: {"description": "Job not finished, part of a project, or its file or printers are gone"},
        422: {"description": "The job's settings no longer pass the checks for a new job (the detail says why)"},
    },
    dependencies=[Depends(require_scope("jobs:write"))],
)
async def reprint_job(job_id: JobId, session: AsyncSession = Depends(get_session)) -> dict:
    """Queue a finished job without a project again, as a new job at the end of the queue: same file and plate, name,
    printers and models, profiles, filament asks and overrides. A process profile left on "printer default" is pinned to
    the one it actually printed with. A project's jobs are reprinted through the project."""
    job = await _get_or_404(job_id, session)
    if job.status not in _REPRINTABLE:
        raise HTTPException(409, f"Job is {job.status}; only a finished, cancelled or failed job can be reprinted")
    if job.project_id is not None:
        raise HTTPException(409, "This job belongs to a project: reprint the project instead")
    source = await session.get(UploadedFile, job.uploaded_file_id)
    if source is None or source.removed or source.missing:
        raise HTTPException(409, "The file this job printed is gone: upload it again and create a new job")
    configs = (await session.execute(select(JobPrinterConfig).where(
        JobPrinterConfig.job_id == job_id, JobPrinterConfig.model_target_id.is_(None)
    ).order_by(JobPrinterConfig.id))).scalars().all()
    targets = (await session.execute(select(JobModelTarget).where(
        JobModelTarget.job_id == job_id).order_by(JobModelTarget.id))).scalars().all()
    if not configs and not targets:
        raise HTTPException(409, "The printer this job was set up for is gone: create a new job from the file")

    details = await job_details.get_details_in(session, job_id, [print_snapshot.FIELD], origin=job_details.CORE_ORIGIN)
    printed = details[print_snapshot.FIELD]["value"] or {}
    order = await session.get(Order, job.order_id) if job.order_id is not None else None
    # A preference may name a printer or model deleted since: a finished job can't be edited, so drop those entries here.
    preference = None
    if job.printer_preference:
        kept = [e for e in job.printer_preference.get("entries", [])
                if await session.get(Printer if isinstance(e, int) else PrinterModelRecord, e) is not None]
        preference = {**job.printer_preference, "entries": kept} if kept else None
    try:
        body = JobCreate(
            name=job.name,
            uploaded_file_id=job.uploaded_file_id,
            plate_number=job.plate_number,
            order_id=order.id if order is not None and order.order_type != "customer" else None,
            customer_id=job.customer_id,
            overrides=job.overrides,
            min_bed_mm=MinBed.model_validate(job.min_bed_mm) if job.min_bed_mm else None,
            printer_preference=PrinterPreference.model_validate(preference) if preference else None,
            save_slice_name=job.save_slice_name,
            hold_on_warning=job.hold_on_warning,
            confirm_unknown_eligibility=job.eligibility_confirmed,
            printer_configs=[PrinterConfigInput(
                printer_id=c.printer_id,
                print_profile=c.print_profile or (printed.get("printer_id") == c.printer_id and printed.get("process_profile")) or "",
                filament_profile=c.filament_profile, tool_index=c.tool_index, filament_map=c.filament_map,
                overrides=c.overrides, **ask_out(c),
            ) for c in configs],
            model_targets=[ModelTargetInput(
                model_uuid=t.model_uuid,
                print_profile=t.print_profile or (
                    t.model_uuid is not None and printed.get("model_uuid") == t.model_uuid and printed.get("process_profile")) or "",
                filament_profile=t.filament_profile, filament_map=t.filament_map, overrides=t.overrides, **ask_out(t),
            ) for t in targets],
        )
    except ValidationError as e:   # stored settings from an older version that a new job would not accept
        raise HTTPException(422, f"This job's settings are no longer valid: {e.errors()[0]['msg']}. "
                                 "Create a new job from the file") from e
    return await create_job(body, session)
