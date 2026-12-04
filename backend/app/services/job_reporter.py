"""The plugin -> core callback for job events (docs/superpowers/specs/2026-10-20-job-events-and-details-design.md §2).

A printer plugin never publishes core events or touches job rows. It tells core what happened through its own `JobReporter`
(`ctx.job_reporter.report(job_id, kind, details=None)`); core checks that the job is on one of that plugin's printers, applies the
state change with the queue's atomic claim, stores `details` in the SAME transaction, and publishes the event with the plugin as its
`origin`. A repeat is a no-op (the loser of the claim publishes nothing), and nothing here ever releases a job from its printer.

`kind`: `started` (the printer began the physical print), `complete`, `failed` (a started print ended in failure) and `blocked`
(a started print is halted: a notice only, the job stays `printing` on its printer)."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from sqlalchemy import func, select, update
from pydantic import ValidationError

from ..database import rows_affected
from ..models import Job, Printer
from . import job_details
from .filament_usage import UsageReport
from ..enums import JobStatus
from ..ids import JobId, PrinterId
from sqlalchemy.ext.asyncio import AsyncSession

KINDS = ("started", "complete", "failed", "blocked")
REPORT_FIELD = "filament_usage_report"     # the plugin's latest usage report for the current attempt (BIZ-366 v2)
REPORTS_FIELD = "filament_usage_reports"   # core's copy of each attempt's latest report ({attempt_id: report}): settlement reads it


class JobReportError(Exception):
    """The report cannot be accepted: unknown job or kind, a job on another plugin's printer, a disabled plugin, a wrong state."""


async def _in_cancel_grace(session: AsyncSession, job_id: JobId, printer_id: PrinterId, context: dict, attempt_id: str) -> bool:
    """A cancelled print's attempt still takes reports until it is settled (its `job.attempt_ended` is delivered after a grace period,
    so the plugin's final summary, sent once the printer stopped, still counts)."""
    from ..models import EventOutbox
    job = await session.get(Job, job_id)
    if job is None or job.status != JobStatus.CANCELLED or not isinstance(context, dict) or context.get("attempt_id") != attempt_id \
            or context.get("printer_id") != printer_id:
        return False
    accounting = (await job_details.get_details_in(session, job_id, ["filament_accounting"], origin="core"))["filament_accounting"]["value"]
    if isinstance(accounting, dict) and attempt_id in (accounting.get("attempts") or {}):
        return False                                  # already settled
    return (await session.execute(select(EventOutbox.id).where(
        EventOutbox.dedup_key == f"job.attempt_ended:{attempt_id}").limit(1))).first() is not None


class JobReporter:
    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id

    async def report_usage(self, job_id: JobId, report: Mapping[str, Any], *, printer_id: PrinterId | None = None) -> bool:
        """Persist the plugin's cumulative per-slot usage (contract v2, `filament_usage.UsageReport`) for the current physical print.

        Plugins read `filament_usage_context.attempt_id` through ctx.job_details, then send monotonically
        increasing revisions, and the last one before reporting `complete` / `failed` (Themis settles the attempt when it ends). Duplicates/out-of-order revisions return False; a report after the print ended (the job is no
        longer printing on this printer) raises JobReportError, so a late final summary is never mistaken for a duplicate.
        Reports do not deduct by themselves;
        successful completion freezes the chosen allocation and drives the inventory outbox.
        """
        from ..eventing.hub import hub
        try:
            parsed = UsageReport.model_validate(report)
        except ValidationError as exc:
            raise JobReportError(f"invalid filament usage report: {exc}") from exc
        _, printer_id = await self._job_and_printer(job_id, printer_id)
        async with hub.session_factory() as session:
            # A conditional write serializes this report with completion and other reports on SQLite.
            # No state/timestamp change: retain the physical attempt's identity.
            guard = await session.execute(update(Job).where(Job.id == job_id, Job.status == JobStatus.PRINTING,
                func.coalesce(Job.assigned_printer_id, Job.printed_on_printer_id) == printer_id).values(updated_at=Job.updated_at))
            context = (await job_details.get_details_in(session, job_id, ["filament_usage_context"], origin="core"))["filament_usage_context"]["value"]
            if rows_affected(guard) == 0 and not await _in_cancel_grace(session, job_id, printer_id, context, parsed.attempt_id):
                job = await session.get(Job, job_id)
                raise JobReportError(f"job {job_id} is no longer printing on printer {printer_id} "
                                     f"(status {getattr(job, 'status', None)!r}): its usage was already settled from the estimate "
                                     "or an earlier report; send reports before completing the job")
            if context is None or parsed.attempt_id != context["attempt_id"]:
                raise JobReportError("filament usage report belongs to another or unknown print attempt")
            saved = (await job_details.get_details_in(session, job_id, [REPORTS_FIELD], origin="core"))[REPORTS_FIELD]["value"]
            reports = dict(saved) if isinstance(saved, dict) else {}
            current = reports.get(parsed.attempt_id)
            if isinstance(current, dict) and current.get("revision", -1) >= parsed.revision:
                return False
            reports[parsed.attempt_id] = parsed.model_dump()
            await job_details.set_details(session, job_id, self.plugin_id, {REPORT_FIELD: parsed.model_dump()})
            await job_details.set_details(session, job_id, "core", {REPORTS_FIELD: reports})
            await session.commit()
        return True

    async def _job_and_printer(self, job_id: JobId, printer_id: PrinterId | None = None) -> tuple[Job, PrinterId]:
        from ..eventing.hub import hub
        from ..plugins.host import plugin_host
        if not plugin_host.is_enabled(self.plugin_id):
            raise JobReportError(f"plugin {self.plugin_id!r} is not enabled")
        async with hub.session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None:
                raise JobReportError(f"job {job_id} does not exist")
            on = job.assigned_printer_id if job.assigned_printer_id is not None else job.printed_on_printer_id
            printer = await session.get(Printer, on) if on is not None else None
            if printer is None or printer.plugin_id != self.plugin_id:
                raise JobReportError(f"job {job_id} is not on a printer of plugin {self.plugin_id!r}")
            if printer_id is None:
                mine = (await session.execute(select(func.count()).select_from(Printer).where(Printer.plugin_id == self.plugin_id))).scalar_one()
                if mine > 1:                          # which of its printers is reporting? Guessing could complete another printer's print
                    raise JobReportError(f"plugin {self.plugin_id!r} serves {mine} printers: pass printer_id= with the report")
            if printer_id is not None and printer_id != printer.id:
                # Same plugin, another printer: e.g. a printer that came back from the dead reporting a job that was requeued and now
                # prints elsewhere. Its report must not touch that print.
                raise JobReportError(f"job {job_id} is on printer {printer.id}, not printer {printer_id}")
            return job, printer.id

    async def report(self, job_id: JobId, kind: str, details: Mapping[str, Any] | None = None, *, reason: str | None = None,
                     printer_id: PrinterId | None = None) -> bool:
        """Report `kind` for `job_id`. Returns True when it changed something, False for a duplicate or a job that is not in a state
        the report applies to (nothing is written or published then). Raises `JobReportError` for a report core must not accept. A plugin
        that serves several printers should pass the reporting `printer_id`: the report is refused when the job is on another one."""
        from .queue_engine import queue_engine
        if kind not in KINDS:
            raise JobReportError(f"unknown job event kind {kind!r}; expected one of {', '.join(KINDS)}")
        job, printer_id = await self._job_and_printer(job_id, printer_id)
        origin = self.plugin_id
        if kind == "complete":
            return await queue_engine.complete_job(job_id, printer_id, origin=origin, details=details)
        if kind == "started":
            return await queue_engine.mark_printing(job_id, printer_id, origin=origin, details=details,
                                                    only_from=(JobStatus.SLICING, JobStatus.SLICED, JobStatus.UPLOADING))
        if kind == "failed":
            return await queue_engine.fail_started_job(job_id, printer_id, origin=origin, details=details, fire_notices=True,
                                                       reason=reason or "the printer reported the print failed")
        return await queue_engine.note_print_blocked(job_id, printer_id, origin=origin, details=details,
                                                     reason=reason or "the printer halted the print")


class JobDetailsReader:
    """Read-only `ctx.job_details`: `await ctx.job_details.get(job_id, ["filament_usage"])`."""
    async def get(self, job_id: JobId, fields: Sequence[str], origin: str | None = None) -> dict[str, job_details.DetailResult]:
        return await job_details.get_details(job_id, fields, origin)


class JobDetailsWriter:
    """`ctx.job_details_writer`: a plugin adds fields to a job (its own, e.g. `filament.cost`) in its own transaction. The origin is
    always the writing plugin; a disabled plugin cannot write. One writer per field is the rule, not yet enforced."""
    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id

    async def set(self, job_id: JobId, details: Mapping[str, Any]) -> None:
        from ..eventing.hub import hub
        from ..plugins.host import plugin_host
        if not plugin_host.is_enabled(self.plugin_id):
            raise JobReportError(f"plugin {self.plugin_id!r} is not enabled")
        async with hub.session_factory() as session:
            if await session.get(Job, job_id) is None:
                raise JobReportError(f"job {job_id} does not exist")
            await job_details.set_details(session, job_id, self.plugin_id, details)
            await session.commit()
