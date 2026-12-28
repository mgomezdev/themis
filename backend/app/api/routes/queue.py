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


async def _needed_grams(j: Job, session: AsyncSession) -> float | None:
    """Grams needed for the spool preflight check: the background test-slice
    estimate if we have one, else the 3MF-parsed plate estimate."""
    needed_g = j.estimate_filament_grams
    if needed_g is not None:
        return needed_g
    uploaded_file = await session.get(UploadedFile, j.uploaded_file_id)
    if uploaded_file is None:
        return None
    plate = next(
        (p for p in (uploaded_file.plates or []) if p.get("plate_number") == j.plate_number),
        None,
    )
    return plate.get("filament_g") if plate else None


async def _enrich(
    j: Job, session: AsyncSession, spools_by_id: dict[str, InvSpool], targets: list[dict]
) -> dict:
    d = _base_dict(j)
    cfg_result = await session.execute(
        select(JobPrinterConfig).where(JobPrinterConfig.job_id == j.id)
    )
    configs = cfg_result.scalars().all()
    d["materials"] = type_labels(configs)

    needed_g = await _needed_grams(j, session)
    eligible = []
    low_stock_warning = None
    for c in configs:
        p = await session.get(Printer, c.printer_id)
        if not p:
            continue
        eligible.append({"id": p.id, "name": p.name})
        if low_stock_warning is None:
            slot = _slot_for_config(c, p.loaded_filaments or [])
            slot_ref = inventory_refs.slot_spool_ref(slot)
            if slot_ref is not None:
                spool = spools_by_id.get(slot_ref)
                if spool is not None:
                    low_stock_warning = check_spool_sufficiency(needed_g, spool)
    d["eligible_printers"] = eligible
    d["model_targets"] = targets
    d["low_stock_warning"] = low_stock_warning
    return d


async def _active_jobs_enriched(session: AsyncSession) -> list[dict]:
    """Fetch all active-status jobs and enrich each with materials, eligible
    printers, and a low_stock_warning — batching the inventory lookup into a
    single fetch_spools() call across every job/config in the list rather than
    one per job (this endpoint is polled frequently by the frontend)."""
    result = await session.execute(
        select(Job)
        .where(Job.status.in_(list(_ACTIVE_STATUSES)))
        .order_by(Job.queue_position.asc())
    )
    jobs = result.scalars().all()

    # First pass: resolve each config's loaded-filament slot so we know whether
    # an inventory lookup is needed at all, and collect the distinct spool ids.
    spool_ids_needed: set[str] = set()
    for j in jobs:
        cfg_result = await session.execute(
            select(JobPrinterConfig).where(JobPrinterConfig.job_id == j.id)
        )
        for c in cfg_result.scalars().all():
            p = await session.get(Printer, c.printer_id)
            if not p:
                continue
            slot = _slot_for_config(c, p.loaded_filaments or [])
            slot_ref = inventory_refs.slot_spool_ref(slot)
            if slot_ref is not None:
                spool_ids_needed.add(slot_ref)

    spools_by_id: dict[str, InvSpool] = {}
    if spool_ids_needed:
        spools_by_id = await inventory_read.spools_by_ref("queue")

    # Second pass: build the enriched dicts using the precomputed spool lookup.
    targets_by_job = await target_dicts_by_job(session, [j.id for j in jobs])
    out = [await _enrich(j, session, spools_by_id, targets_by_job[j.id]) for j in jobs]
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
    for update in body.positions:
        job = await session.get(Job, update.job_id)
        if job is None:
            raise HTTPException(404, f"Job {update.job_id} not found")
        if job.status not in _ACTIVE_STATUSES:
            raise HTTPException(422, f"Job {update.job_id} has status {job.status!r} and cannot be reordered")
        job.queue_position = update.queue_position
        job.updated_at = now
    await session.commit()
    # Return updated queue
    return await _active_jobs_enriched(session)
