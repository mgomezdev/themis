"""Dispatch explainer (BIZ-411): why each printer was or wasn't picked for a queued job, and why a printer isn't taking work.

Read-only. Every verdict comes from `queue/dispatch_rules.py` — the same rules the queue engine's claim loop walks — so the
explainer can't disagree with what the queue does. Head-of-line ordering is the one thing it reports rather than re-derives:
an eligible printer takes the first eligible job in queue order, so `explain_printer` names that job.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..ids import JobId, PrinterId
from ..models import Job, JobPrinterConfig, Printer, Project, UploadedFile
from .queue import dispatch_rules
from .queue.dispatch_rules import Exclusion

if TYPE_CHECKING:
    from .queue_engine import QueueEngine

_CLAIMABLE = (JobStatus.QUEUED, JobStatus.BLOCKED)
_JOB_LIMIT = 50


@dataclass(frozen=True)
class Verdict:
    eligible: bool
    reason: str | None
    rule: str | None
    level: str | None          # "printer" (it takes no work at all), "job" (it passes over this job), None when eligible

    @classmethod
    def of(cls, ex: Exclusion, level: str) -> Verdict:
        return cls(ex.eligible, ex.reason, ex.rule, None if ex.eligible else level)


def _now() -> str:
    from .queue_engine import _now as engine_now
    return engine_now()


def job_gate(job: Job, project: Project | None) -> str | None:
    """Why no printer looks at `job` at all (its own state), or None."""
    if job.status not in _CLAIMABLE:
        return f"Job is {job.status}: only queued and blocked jobs are dispatched"
    if project is not None and project.stage != "queued":
        return "Its project isn't queued yet"
    if job.not_before is not None and job.not_before > _now():
        return f"Scheduled: not before {job.not_before}"
    return None


async def _printers(session: AsyncSession) -> dict[PrinterId, Printer]:
    return {PrinterId(p.id): p for p in (await session.execute(select(Printer).order_by(Printer.name))).scalars()}


async def explain_job(engine: QueueEngine, session: AsyncSession, job: Job) -> dict[str, Any]:
    project = await session.get(Project, job.project_id) if job.project_id is not None else None
    configs = {c.printer_id: c for c in (await session.execute(
        select(JobPrinterConfig).where(JobPrinterConfig.job_id == job.id))).scalars()}
    printers = await _printers(session)
    rows = []
    for pid, printer in printers.items():
        config = configs.get(pid)
        if config is None:
            verdict = Verdict(False, "Not a target for this job (no profile for this printer)", "target", "job")
        else:
            verdict = Verdict.of(await dispatch_rules.printer_exclusion(session, engine._mgr, printer, printers=printers),
                                 "printer")
            if verdict.eligible:
                ctx = await dispatch_rules.claim_context(session, printer)
                verdict = Verdict.of(await dispatch_rules.job_exclusion(engine, session, job, config, printer, ctx), "job")
        rows.append({"printer_id": pid, "printer_name": printer.name, **asdict(verdict)})
    rows.sort(key=lambda r: (not r["eligible"], r["level"] == "job" and r["rule"] == "target", r["printer_name"].lower()))
    return {"job_id": job.id, "status": job.status, "job_reason": job_gate(job, project), "printers": rows}


async def explain_printer(engine: QueueEngine, session: AsyncSession, printer: Printer) -> dict[str, Any]:
    printers = await _printers(session)
    gate = await dispatch_rules.printer_exclusion(session, engine._mgr, printer, printers=printers)
    stmt = (select(Job, JobPrinterConfig, Project)
            .join(JobPrinterConfig, (JobPrinterConfig.job_id == Job.id) & (JobPrinterConfig.printer_id == printer.id))
            .outerjoin(Project, Project.id == Job.project_id)
            .where(Job.status.in_(_CLAIMABLE))
            .order_by(Job.queue_position.asc()).limit(_JOB_LIMIT))
    ctx = await dispatch_rules.claim_context(session, printer)
    jobs = []
    next_job: JobId | None = None
    for job, config, project in (await session.execute(stmt)).all():
        reason = job_gate(job, project)
        if reason:
            verdict = Verdict(False, reason, "job_state", "job")
        else:
            verdict = Verdict.of(await dispatch_rules.job_exclusion(engine, session, job, config, printer, ctx), "job")
        if verdict.eligible and next_job is None:
            next_job = job.id
        upload = await session.get(UploadedFile, job.uploaded_file_id)
        jobs.append({"job_id": job.id, "name": f"{upload.original_filename if upload else 'Job'} · plate {job.plate_number}",
                     **asdict(verdict)})
    return {"printer_id": printer.id, "printer_name": printer.name, "eligible": gate.eligible, "reason": gate.reason,
            "rule": gate.rule, "next_job_id": next_job if gate.eligible else None, "jobs": jobs}
