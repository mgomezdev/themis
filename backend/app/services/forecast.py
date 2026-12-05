"""Fleet timeline forecast (BIZ-397): one lane per printer, with the job it is printing and the queued jobs laid out where
they are expected to run.

A greedy replay of the queue, not the queue engine itself: jobs in queue order each go to the candidate printer (a
`job_printer_configs` row that isn't `slice_failed`, allowed by a strict preference) that can start it soonest; a job
claimed for a printer (sliced) or planned for one that still holds it (`planned_printer.holds`) goes only there. A start
waits for `not_before` and for the printer's next available time (outside its schedule's window, or never while its queue
is switched off by hand or paused by Themis); a print may run past the window's end, as on the printer. Length is the
job's estimate, else PLACEHOLDER marked `estimated`; a running job's length is the printer's reported remaining time
(else its whole estimate). A candidate must also fit the job: its bed holds the plate (`bed_requirement`) and its loaded
filament matches (`filament_matching`, inventory conflicts read once per printer). BIZ-402 priority timeblocks reordering
long jobs are left to the queue."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..models import AvailabilitySchedule, Job, JobPrinterConfig, Printer, Project, UploadedFile
from . import bed_requirement, filament_matching, planned_printer, schedules
from .printer_identity import dormant_reason
from .queue import preference

PLACEHOLDER = timedelta(hours=1)
HORIZON = timedelta(hours=48)
MAX_JOBS = 300
_WAITING = (JobStatus.QUEUED, JobStatus.BLOCKED, JobStatus.SLICED)
_MOVABLE = (JobStatus.QUEUED, JobStatus.BLOCKED)   # what PUT /jobs/{id}/planned-printer accepts
_ACTIVE = (JobStatus.SLICING, JobStatus.UPLOADING, JobStatus.PRINTING, JobStatus.PAUSED)   # holds its printer now


@dataclass
class _Lane:
    printer: Printer
    free_at: datetime
    unavailable: list[dict[str, Any]] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    never: bool = False           # queue off by hand / by Themis: nothing starts on it

    def next_start(self, at: datetime) -> datetime:
        at = max(at, self.free_at)
        for block in self.unavailable:
            if block["start"] <= at < block["end"]:
                at = block["end"]
        return at


def _iso(d: datetime) -> str:
    return d.isoformat()


def _off_reason(p: Printer) -> str:
    return p.queue_paused_reason or "Queue switched off"


async def build(session: AsyncSession, now: datetime, live: Callable[[int], dict[str, Any] | None],
                is_dead: Callable[[int], bool] | None = None) -> dict[str, Any]:
    """`live(printer_id)` is the printer's normalized live state (None when offline)."""
    tz: tzinfo = await schedules.themis_zone(session)
    end = now + HORIZON
    printers = [p for p in (await session.execute(select(Printer).order_by(Printer.id))).scalars()
                if p.enabled and dormant_reason(p.plugin_id) is None]
    sched_ids = {p.schedule_id for p in printers if p.schedule_id is not None}
    sched = {s.id: s for s in (await session.execute(
        select(AvailabilitySchedule).where(AvailabilitySchedule.id.in_(sched_ids)))).scalars()} if sched_ids else {}
    lanes: dict[int, _Lane] = {}
    for p in printers:
        lane = lanes[p.id] = _Lane(p, now)
        s = sched.get(p.schedule_id) if p.schedule_id is not None and not p.schedule_paused else None
        if not p.queue_on and not schedules.is_off_schedule(p):
            lane.never = True
            lane.unavailable.append({"start": now, "end": end, "reason": _off_reason(p)})
        elif s is not None:
            lane.unavailable += [{"start": a, "end": b, "reason": f"Off schedule: {s.name}"}
                                 for a, b in schedules.off_intervals(s, tz, now, end)]

    names: dict[int, str] = {}

    def label(j: Job) -> str:
        return f"{names.get(j.uploaded_file_id, 'Job')} · plate {j.plate_number}"

    printing = (await session.execute(select(Job).where(Job.status.in_(_ACTIVE)))).scalars().all()
    # Jobs of a project only become claimable once the project is promoted to "queued" (as in the claim query).
    waiting = (await session.execute(
        select(Job).outerjoin(Project, Project.id == Job.project_id)
        .where(Job.status.in_(_WAITING), Job.queue_position.is_not(None))
        .where(or_(Job.project_id.is_(None), Project.stage == "queued"))
        .order_by(Job.queue_position, Job.id).limit(MAX_JOBS))).scalars().all()
    # A job claimed for a printer (sliced, about to start there) goes ahead of the queue on that printer.
    waiting = sorted(waiting, key=lambda j: 0 if j.status == JobStatus.SLICED and j.assigned_printer_id is not None else 1)
    file_ids = {j.uploaded_file_id for j in [*printing, *waiting]}
    if file_ids:
        names.update((await session.execute(select(UploadedFile.id, UploadedFile.original_filename)
                                             .where(UploadedFile.id.in_(file_ids)))).all())
    for j in printing:
        lane = lanes.get(j.assigned_printer_id) if j.assigned_printer_id is not None else None
        if lane is None:
            continue
        state = live(lane.printer.id) or {}
        minutes = state.get("remaining_time") or 0
        estimated = not minutes and not j.estimate_seconds      # placeholder only when there's neither
        length = timedelta(minutes=minutes) if minutes else (
            timedelta(seconds=j.estimate_seconds) if j.estimate_seconds else PLACEHOLDER)
        lane.free_at = max(lane.free_at, now + length)
        lane.items.append({"job_id": j.id, "name": label(j), "status": j.status, "start": _iso(now),
                           "end": _iso(now + length), "estimated": estimated, "draggable": False, "planned": False})

    configs: dict[int, list[JobPrinterConfig]] = {}
    if waiting:
        for c in (await session.execute(select(JobPrinterConfig).where(
                JobPrinterConfig.job_id.in_([j.id for j in waiting])))).scalars():
            configs.setdefault(c.job_id, []).append(c)

    unplaced: list[dict[str, Any]] = []
    memo: dict[Any, Any] = {}

    async def fits(j: Job, c: JobPrinterConfig, p: Printer) -> bool:
        """The bed and filament checks of the claim (`planned_printer.ineligible_reason`), cached per printer."""
        if j.min_bed_mm:
            bkey = ("bed", p.id, tuple(sorted(j.min_bed_mm.items())))
            if bkey not in memo:
                memo[bkey] = await bed_requirement.reason(session, j.min_bed_mm, p) is None
            if not memo[bkey]:
                return False
        ckey = ("conflicts", p.id)
        if ckey not in memo:
            memo[ckey] = await filament_matching.conflicts_for(list(p.loaded_filaments or []))
        return filament_matching.evaluate_for_printer(c, p, memo[ckey]).eligible

    for j in waiting:
        if j.status == JobStatus.SLICED and j.assigned_printer_id is not None:
            candidates = [lanes[j.assigned_printer_id]] if j.assigned_printer_id in lanes else []
        elif j.planned_printer_id in lanes and await planned_printer.holds(session, j, is_dead, memo):
            candidates = [lanes[j.planned_printer_id]]
        else:
            allowed = [c for c in configs.get(j.id, []) if not c.slice_failed and c.printer_id in lanes
                       and not lanes[c.printer_id].never and preference.allowed(j.printer_preference, lanes[c.printer_id].printer)]
            candidates = [lanes[c.printer_id] for c in allowed if await fits(j, c, lanes[c.printer_id].printer)]
            if allowed and not candidates:
                unplaced.append({"job_id": j.id, "name": label(j),
                                 "reason": "No available printer has a bed or loaded filament that fits it"})
                continue
        candidates = [lane for lane in candidates if not lane.never]
        if not candidates:
            unplaced.append({"job_id": j.id, "name": label(j), "reason": "No printer that can take it is available"})
            continue
        earliest = now
        if j.not_before:
            try:
                nb = datetime.fromisoformat(j.not_before)
                earliest = max(now, nb if nb.tzinfo else nb.replace(tzinfo=now.tzinfo))
            except ValueError:
                pass
        lane = min(candidates, key=lambda ln: (ln.next_start(earliest), ln.printer.id))
        start = lane.next_start(earliest)
        estimated = not j.estimate_seconds
        length = timedelta(seconds=j.estimate_seconds) if j.estimate_seconds else PLACEHOLDER
        lane.free_at = start + length
        lane.items.append({"job_id": j.id, "name": label(j), "status": j.status, "start": _iso(start),
                           "end": _iso(start + length), "estimated": estimated, "draggable": j.status in _MOVABLE,
                           "planned": j.planned_printer_id == lane.printer.id})

    return {
        "generated_at": _iso(now), "horizon_end": _iso(end),
        "lanes": [{"printer_id": ln.printer.id, "name": ln.printer.name, "online": live(ln.printer.id) is not None,
                   "unavailable": [{**u, "start": _iso(u["start"]), "end": _iso(u["end"])} for u in ln.unavailable],
                   "items": ln.items} for ln in lanes.values()],
        "unplaced": unplaced,
    }
