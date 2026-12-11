# pyright: reportPrivateUsage=false
"""The rules that decide whether a printer takes a job (BIZ-411): one place, used by dispatch and by the explainer.

Two levels, checked in the order the queue engine checks them:

* `printer_exclusion` — why the printer takes no queue work at all (offline, plate not cleared, queue off, outside its
  schedule, held, no power slot, a plugin's own reason ...). The queue cycle skips such a printer.
* `job_exclusion` — why this printer passes over this job (bed too small, filament, preference, waiver ...). The claim loop
  in `QueueEngine._try_claim_for_printer` walks the queue with it, so the explainer can't disagree with dispatch.

A reason is a short sentence for a person. `Exclusion.blocks` marks the one case that blocks the job instead of skipping it
(its slice already failed on this printer: head-of-line, see the claim loop).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...ids import PrinterId
from ...models import Job, JobPrinterConfig, Printer, UploadedFile
from .. import bed_requirement, filament_matching, part_waivers, planned_printer, power_budget, printer_holds, schedules
from . import preference

if TYPE_CHECKING:
    from ..printer_manager import PrinterManager
    from ..queue_engine import QueueEngine


@dataclass(frozen=True)
class Exclusion:
    reason: str | None
    rule: str | None = None                  # a stable key for the rule ("bed", "filament", ...); None when eligible
    blocks: bool = False
    fit: Any = None                          # the filament verdict, when the job is eligible

    @property
    def eligible(self) -> bool:
        return self.reason is None


ELIGIBLE = Exclusion(None)


@dataclass
class ClaimContext:
    """What a claim pass computes once per printer and every job's check reads."""
    conflicts: Any
    waived: set[str]
    only_job: int | None
    plan_memo: dict[Any, Any] = field(default_factory=dict[Any, Any])


async def claim_context(session: AsyncSession, printer: Printer) -> ClaimContext:
    return ClaimContext(conflicts=await filament_matching.conflicts_for(list(printer.loaded_filaments or [])),
                        waived=await part_waivers.waived_keys(session, printer.id),
                        only_job=printer.test_print_job_id)


def plugin_exclusion(mgr: PrinterManager, printer_id: PrinterId) -> str | None:
    """A printer plugin's own reason this printer takes no queue work now (`AbstractPrinterClient.dispatch_exclusion`)."""
    try:
        client = mgr.get_client(printer_id)
    except (KeyError, ValueError):
        return None
    hook = getattr(client, "dispatch_exclusion", None)
    if not callable(hook):
        return None
    try:
        reason = hook()
    except Exception:
        return None
    return reason if isinstance(reason, str) and reason.strip() else None


async def printer_exclusion(session: AsyncSession, mgr: PrinterManager, printer: Printer, *,
                            printers: Mapping[PrinterId, Printer] | None = None) -> Exclusion:
    """Why `printer` claims no queue work right now, in the queue cycle's order; ELIGIBLE if it would look at the queue."""
    pid = PrinterId(printer.id)
    if not printer.enabled:
        return Exclusion("Printer is disabled", "disabled")
    if not printer.configured or printer.topology is None or printer.topology_error:
        return Exclusion("Printer setup isn't confirmed by a connection yet", "unconfigured")
    if not mgr.is_printer_ready(pid):
        if mgr.is_awaiting_plate_clear(pid):
            return Exclusion("Plate not cleared: mark the printer ready for new work", "plate")
        try:
            client = mgr.get_client(pid)
            connected = bool(getattr(client, "connected", False))
        except (KeyError, ValueError):
            connected = False
        return Exclusion("Printer is busy" if connected else "Printer is offline", "busy" if connected else "offline")
    if schedules.is_off_schedule(printer):
        return Exclusion("Outside its availability schedule", "schedule")
    if not printer.queue_on:
        return Exclusion(printer.queue_paused_reason or "Queue is switched off", "queue_off")
    if printer.awaiting_plate_clear:
        return Exclusion("Plate not cleared: mark the printer ready for new work", "plate")
    holds = (await printer_holds.reasons(session, [printer])).get(printer.id)
    if holds:
        return Exclusion(f"Held: {holds[0]}", "held")
    if printers is None:
        printers = {pid: printer}
    if not power_budget.slot_free(pid, printers, await power_budget.budget(session)):
        return Exclusion(power_budget.WAITING_REASON, "power")
    plugin = plugin_exclusion(mgr, pid)
    if plugin:
        return Exclusion(plugin, "plugin")
    if printer.test_print_job_id is None and part_waivers.stopped(
            printer, len(await part_waivers.waived_keys(session, printer.id)), await part_waivers.fleet_limits(session)):
        return Exclusion("Pulled from the queue: waived for too many parts", "waivers")
    return ELIGIBLE


async def job_exclusion(engine: QueueEngine, session: AsyncSession, job: Job, config: JobPrinterConfig, printer: Printer,
                        ctx: ClaimContext) -> Exclusion:
    """Why `printer` passes over `job`, in the claim loop's order; ELIGIBLE (with the filament fit) if it would take it."""
    from ..queue_engine import missing_process_reason
    if ctx.only_job is not None and job.id != ctx.only_job:
        return Exclusion("Printer is waiting for its test print", "test_print")
    bed = await bed_requirement.reason(session, job.min_bed_mm, printer)
    if bed:
        return Exclusion(bed, "bed")
    planned = job.planned_printer_id
    if planned is not None and planned != printer.id \
            and await planned_printer.holds(session, job, lambda pid: engine._mgr.is_dead(PrinterId(pid)), ctx.plan_memo):
        return Exclusion("Planned for another printer", "planned")
    if planned == printer.id:
        if not preference.allowed(job.printer_preference, printer):
            return Exclusion("Not one of the job's required printers", "preference")
    elif await preference.defer(engine, session, job, printer):
        if not preference.allowed(job.printer_preference, printer):
            return Exclusion("Not one of the job's required printers", "preference")
        return Exclusion("Left for a printer the job prefers", "preference")
    if ctx.waived and job.id != ctx.only_job and await part_waivers.keys_of_job(session, job) & ctx.waived:
        return Exclusion("Waived for a part in this job (it failed here before)", "waiver")
    if config.slice_failed:
        return Exclusion(config.slice_error or "slicing failed", "slice_failed", blocks=True)
    fit = filament_matching.evaluate_for_printer(config, printer, ctx.conflicts)
    if not fit.eligible:
        detail = "; ".join(r for r in fit.reasons if r)
        return Exclusion(f"No matching filament loaded{': ' + detail if detail else ''}", "filament")
    process = missing_process_reason(await session.get(UploadedFile, job.uploaded_file_id), config, printer)
    if process:
        return Exclusion(process, "process")
    return Exclusion(None, fit=fit)
