from __future__ import annotations
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import require_scope
from ...database import get_session
from ...models import Job, JobPrinterConfig, Printer, UploadedFile
from ...services import plate_counts
from ...services import power_budget
from ...services.queue_engine import _slot_for_config
from ._filament_ask import type_labels
from ...services.model_targets import target_dicts_by_job
from ...plugins.capabilities.filament_inventory import InvSpool
from ...services.inventory import read as inventory_read, refs as inventory_refs
from ...services.inventory.preflight import check_spool_sufficiency
from ...enums import JobStatus
from ...ids import JobId
from ..schemas.jobs import QueueJobOut, QueuePoolOut

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/queue", tags=["queue"])

_ACTIVE_STATUSES = {JobStatus.QUEUED, JobStatus.SLICING, JobStatus.SLICED, JobStatus.UPLOADING, JobStatus.PRINTING, JobStatus.PAUSED, JobStatus.BLOCKED, JobStatus.FAILED}


class PositionUpdate(BaseModel):
    job_id: JobId
    queue_position: float


class ReorderRequest(BaseModel):
    positions: list[PositionUpdate]


def _base_dict(j: Job) -> dict:
    return {
        "id": j.id,
        "name": j.name,
        "uploaded_file_id": j.uploaded_file_id,
        "plate_number": j.plate_number,
        "project_plate_number": None,
        "project_plate_count": None,
        "order_id": j.order_id,
        "project_id": j.project_id,
        "assigned_printer_id": j.assigned_printer_id,
        "queue_position": j.queue_position,
        "status": j.status,
        "block_reason": j.block_reason,
        "created_at": j.created_at,
        "updated_at": j.updated_at,
        # Same sources as `jobs._to_dict`: the queue card shows the project, the not-before time and the slice estimates
        "estimate_status": j.estimate_status,
        "estimate_seconds": j.estimate_seconds,
        "estimate_filament_grams": j.estimate_filament_grams,
        "not_before": j.not_before,
        # Slicing cache (BIZ-194 queue markers)
        "save_slice": bool(j.save_slice),
        "save_slice_name": j.save_slice_name,
        "allow_cached_slice": bool(j.allow_cached_slice),
        "sliced_version_id": j.sliced_version_id,
        "slice_cache_info": j.slice_cache_info,
        "pool_group_id": j.pool_group_id,          # BIZ-362: the pool this plate was packed from at claim time
        # sliced but not starting: held on a warning, or (BIZ-412) its printer has no heating slot yet
        "waiting_reason": power_budget.job_waiting_reason(j),
    }


def _needed_grams(j: Job, uploaded_file: UploadedFile | None) -> float | None:
    """Grams needed for the spool preflight check: the background test-slice
    estimate if we have one, else the 3MF-parsed plate estimate."""
    if j.estimate_filament_grams is not None:
        return j.estimate_filament_grams
    if uploaded_file is None:
        return None
    plate = next((p for p in (uploaded_file.plates or []) if p.get("plate_number") == j.plate_number), None)
    return plate.get("filament_g") if plate else None


async def _active_jobs_enriched(session: AsyncSession) -> list[dict]:
    """All active-status jobs with materials, eligible printers and a low_stock_warning. This endpoint is polled by every open
    screen, so each table (and the inventory) is read once for the whole list, never per job."""
    jobs = (await session.execute(
        select(Job).where(Job.status.in_(list(_ACTIVE_STATUSES))).order_by(Job.queue_position.asc()))).scalars().all()
    job_ids = [j.id for j in jobs]
    printers = {p.id: p for p in (await session.execute(select(Printer))).scalars()}
    # A config whose printer is gone still counts towards `materials`, as the job's own record of what it asked for.
    configs: dict[int, list[JobPrinterConfig]] = {}
    slot_refs: dict[tuple[int, int], str] = {}                  # (job, printer) -> the spool in the slot that config would print from
    for c in (await session.execute(select(JobPrinterConfig).where(JobPrinterConfig.job_id.in_(job_ids)))).scalars():
        configs.setdefault(c.job_id, []).append(c)
        if (p := printers.get(c.printer_id)) is not None:
            ref = inventory_refs.slot_spool_ref(_slot_for_config(c, p.loaded_filaments or []))
            if ref is not None:
                slot_refs[c.job_id, c.printer_id] = ref
    file_ids = {j.uploaded_file_id for j in jobs if j.estimate_filament_grams is None and j.uploaded_file_id is not None}
    files = {f.id: f for f in (await session.execute(select(UploadedFile).where(UploadedFile.id.in_(file_ids)))).scalars()} if file_ids else {}
    spools: dict[str, InvSpool] = await inventory_read.spools_by_ref("queue") if slot_refs else {}
    targets = await target_dicts_by_job(session, job_ids)

    out = []
    for j in jobs:
        mine = configs.get(j.id, [])
        eligible = [p for c in mine if (p := printers.get(c.printer_id)) is not None]
        needed_g = _needed_grams(j, files.get(j.uploaded_file_id) if j.uploaded_file_id is not None else None)
        refs = (slot_refs.get((j.id, p.id)) for p in eligible)
        warnings = (check_spool_sufficiency(needed_g, spools[ref]) for ref in refs if ref in spools)
        out.append({**_base_dict(j), "materials": type_labels(mine), "eligible_printers": [{"id": p.id, "name": p.name} for p in eligible],
                    "model_targets": targets[j.id], "low_stock_warning": next((w for w in warnings if w is not None), None)})
    await plate_counts.add_places(session, jobs, out)
    return out


@router.get("", summary="Get active queue", response_model=list[QueueJobOut], response_model_exclude_unset=True,
            dependencies=[Depends(require_scope("queue:read"))])
async def get_queue(session: AsyncSession = Depends(get_session)) -> list[dict]:
    """All jobs in an active status (queued, slicing, uploading, printing, paused, blocked, failed)
    ordered by queue position ascending."""
    return await _active_jobs_enriched(session)


@router.get("/pools", summary="Active print pools", response_model=list[QueuePoolOut], dependencies=[Depends(require_scope("queue:read"))])
async def get_queue_pools(session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Pooled print groups of queued projects (BIZ-362), in queue order: each is one queue entry that idle printers pack their
    next plate from. `warning` says why one is stuck (no eligible printer can take its remaining parts)."""
    from ...models import Project
    from ...services import pools
    out = []
    for g in await pools.active_pools(session):
        project = await session.get(Project, g.project_id)
        out.append({"group_id": g.id, "name": g.name, "project_id": g.project_id, "project_name": project.name if project else None,
                    "queue_position": g.queue_position, **await pools.stats(session, g),
                    "waiting": await pools.waiting_count(session, g.id),
                    "warning": await pools.warning(session, g)})
    return out


@router.patch(
    "/reorder",
    summary="Reorder queue",
    response_model=list[QueueJobOut],
    response_model_exclude_unset=True,
    responses={
        404: {"description": "Job not found"},
        422: {"description": "Job is not in an active status and cannot be reordered"},
    },
    dependencies=[Depends(require_scope("queue:write"))],
)
async def reorder_queue(
    body: ReorderRequest,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """Set explicit queue positions for one or more active jobs. Returns the full updated queue."""
    now = datetime.now(timezone.utc).isoformat()
    jobs = {j.id: j for j in (await session.execute(select(Job).where(Job.id.in_([u.job_id for u in body.positions])))).scalars()}
    for update in body.positions:
        job = jobs.get(update.job_id)
        if job is None:
            raise HTTPException(404, f"Job {update.job_id} not found")
        if job.status not in _ACTIVE_STATUSES:
            raise HTTPException(422, f"Job {update.job_id} has status {job.status!r} and cannot be reordered")
        job.queue_position = update.queue_position
        job.updated_at = now
    await session.commit()
    # Return updated queue
    return await _active_jobs_enriched(session)
