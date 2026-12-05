"""A job's planned printer (BIZ-397): set by dragging a queued job between lanes of the fleet timeline.

While the planned printer is eligible for the job, the queue gives the job only to it (other printers skip it, not
head-of-line); once it stops being eligible (disabled, dead, filament changed, its slice failed, removed as a target) the job
falls back to any eligible printer. A printer that is merely off schedule still holds its plan (it takes the job at its
next start); one whose queue was switched off by hand or paused by Themis does not. Eligibility is the claim loop's own per-printer checks, so the timeline can refuse a drop
for the same reason the queue would skip it."""
from __future__ import annotations

from collections.abc import Callable
from collections.abc import Set as AbstractSet
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Job, JobPrinterConfig, Printer
from . import bed_requirement, filament_matching, part_waivers, schedules
from .printer_identity import dormant_reason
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


async def _claims_at_all(session: AsyncSession, printer: Printer, memo: dict[Any, Any]) -> bool:
    """The printer-level gates of `QueueEngine._try_claim_for_printer`: a printer failing one claims nothing."""
    key = ("printer", printer.id)
    if key not in memo:
        ok = (dormant_reason(printer.plugin_id) is None and bool(printer.configured) and printer.topology is not None
              and not printer.topology_error and printer.test_print_job_id is None
              and (printer.queue_on or schedules.is_off_schedule(printer)))
        if ok:
            waived = await part_waivers.waived_keys(session, printer.id)
            ok = not part_waivers.stopped(printer, len(waived), await part_waivers.fleet_limits(session))
            memo[("waived", printer.id)] = waived
        memo[key] = ok
    return memo[key]


async def holds(session: AsyncSession, job: Job, is_dead: Callable[[int], bool] | None = None,
                memo: dict[Any, Any] | None = None) -> bool:
    """True while the job's planned printer could take it (other printers then leave the job to it). `memo` caches the
    per-printer checks (and the filament conflicts, an inventory read) across calls in one queue pass or forecast."""
    if job.planned_printer_id is None:
        return False
    memo = {} if memo is None else memo
    printer = await session.get(Printer, job.planned_printer_id)
    if printer is None or (is_dead is not None and is_dead(printer.id)):
        return False
    if not await _claims_at_all(session, printer, memo):
        return False                    # switched off by hand, paused by Themis, dormant, unconfigured, waiver-stopped...
    if memo[("waived", printer.id)] and await part_waivers.keys_of_job(session, job) & memo[("waived", printer.id)]:
        return False                    # a part of this job is waived on it
    ckey = ("conflicts", printer.id)
    if ckey not in memo:
        memo[ckey] = await filament_matching.conflicts_for(list(printer.loaded_filaments or []))
    return await ineligible_reason(session, job, printer, memo[ckey]) is None
