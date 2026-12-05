"""A job's planned printer (BIZ-397): set by dragging a queued job between lanes of the fleet timeline.

While the planned printer is eligible for the job, the queue gives the job only to it (other printers skip it, not
head-of-line); once it stops being eligible (disabled, dead, filament changed, its slice failed, removed as a target) the job
falls back to any eligible printer. A printer that is merely off schedule still holds its plan (it takes the job at its
next start); one whose queue was switched off by hand or paused by Themis does not. Eligibility is the claim loop's own per-printer checks, so the timeline can refuse a drop
for the same reason the queue would skip it."""
from __future__ import annotations

from collections.abc import Callable
from collections.abc import Set as AbstractSet

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Job, JobPrinterConfig, Printer
from . import bed_requirement, filament_matching, schedules
from .queue import preference


async def ineligible_reason(session: AsyncSession, job: Job, printer: Printer,
                            conflicts: AbstractSet[int] | None = None) -> str | None:
    """Why `printer` can't take `job` (None = it can)."""
    if not printer.enabled:
        return f"{printer.name} is disabled"
    config = (await session.execute(select(JobPrinterConfig).where(
        JobPrinterConfig.job_id == job.id, JobPrinterConfig.printer_id == printer.id))).scalar_one_or_none()
    if config is None:
        return f"{printer.name} isn't one of this job's printers (model or compatibility)"
    if config.slice_failed:
        return f"Slicing this job for {printer.name} failed"
    if not preference.allowed(job.printer_preference, printer):
        return f"This job is set to print only on its preferred printers, and {printer.name} isn't one"
    bed = await bed_requirement.reason(session, job.min_bed_mm, printer)
    if bed:
        return bed
    if conflicts is None:
        conflicts = await filament_matching.conflicts_for(list(printer.loaded_filaments or []))
    fit = filament_matching.evaluate_for_printer(config, printer, conflicts)
    if not fit.eligible:
        return f"{printer.name}: " + ("; ".join(fit.reasons) or "filament doesn't match")
    return None


async def holds(session: AsyncSession, job: Job, is_dead: Callable[[int], bool] | None = None) -> bool:
    """True while the job's planned printer could take it (other printers then leave the job to it)."""
    if job.planned_printer_id is None:
        return False
    printer = await session.get(Printer, job.planned_printer_id)
    if printer is None or (is_dead is not None and is_dead(printer.id)):
        return False
    if not printer.queue_on and not schedules.is_off_schedule(printer):
        return False                    # switched off by hand or paused by Themis: don't hold the job for it
    return await ineligible_reason(session, job, printer) is None
