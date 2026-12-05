"""Printer availability schedules (BIZ-403): daily windows whose start/end events switch assigned printers' queue processing
on/off (services/schedules.py). They govern queue pulls only: a direct print is never blocked by a schedule."""
from __future__ import annotations

from contextlib import AsyncExitStack

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Self

from ...auth import require_scope
from ...database import get_session
from ...ids import PrinterId
from ...models import AvailabilitySchedule, Printer
from ...services import print_start, schedules, scheduling
from ...services.queue_engine import queue_engine
from ..schemas.common import DeletedOut
from ..schemas.schedules import ScheduleOut, ScheduleResumeOut

router = APIRouter(prefix="/api/v1", tags=["schedules"])

_APPLY_NOW = ("true: set each affected printer's queue to what the window says right now; false: change nothing now, only the "
              "next start/end event acts")


def _hhmm(v: str | None) -> str | None:
    if v is not None:
        scheduling.parse_hhmm(v)          # ValueError -> 422
    return v


class ScheduleIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    start_time: str = Field(description="HH:MM in the Themis timezone: the assigned printers' queue switches on")
    end_time: str = Field(description="HH:MM: the queue switches off; before start_time runs past midnight")
    printer_ids: list[PrinterId] = Field(default_factory=list, description="Printers to assign (moved off any other schedule)")
    apply_now: bool = Field(False, description=_APPLY_NOW)

    _times = field_validator("start_time", "end_time")(_hhmm)

    @model_validator(mode="after")
    def _distinct(self) -> Self:
        if self.start_time == self.end_time:
            raise ValueError("start_time and end_time must differ")
        return self


class SchedulePatch(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str | None = Field(None, min_length=1, max_length=80)
    start_time: str | None = None
    end_time: str | None = None
    printer_ids: list[PrinterId] | None = Field(None, description="The full set of assigned printers (replaces it)")
    apply_now: bool = Field(False, description=_APPLY_NOW + " (affects printers added, or every printer when the times change)")

    _times = field_validator("start_time", "end_time")(_hhmm)


class ResumeIn(BaseModel):
    apply_now: bool = Field(False, description=_APPLY_NOW)


async def _printers_of(session: AsyncSession, schedule_id: int) -> list[Printer]:
    return list((await session.execute(select(Printer).where(Printer.schedule_id == schedule_id).order_by(Printer.id))).scalars())


async def _out(session: AsyncSession, s: AvailabilitySchedule) -> dict:
    tz = await schedules.themis_zone(session)
    now = schedules.utcnow()
    nxt = schedules.next_event(s, tz, now)
    return {"id": s.id, "name": s.name, "start_time": s.start_time, "end_time": s.end_time,
            "printer_ids": [p.id for p in await _printers_of(session, s.id)],
            "available_now": schedules.available_at(s.start_time, s.end_time, schedules.local_now(tz, now)),
            "next_event": {"kind": nxt.kind, "at": nxt.at.isoformat()}}


async def _load_printers(session: AsyncSession, ids: list[PrinterId]) -> list[Printer]:
    wanted = sorted(set(ids))
    found = list((await session.execute(select(Printer).where(Printer.id.in_(wanted)).order_by(Printer.id))).scalars())
    missing = sorted(set(wanted) - {p.id for p in found})
    if missing:
        raise HTTPException(422, f"Unknown printer id(s): {', '.join(map(str, missing))}")
    return found


async def _locked(stack: AsyncExitStack, ids: list[int]) -> None:
    """Hold each printer's start lock (ascending id, so concurrent callers can't deadlock) while its queue switch changes."""
    for pid in sorted(set(ids)):
        await stack.enter_async_context(print_start.lock_for(PrinterId(pid)))


@router.get("/schedules", summary="List availability schedules", response_model=list[ScheduleOut],
            dependencies=[Depends(require_scope("settings:read"))])
async def list_schedules(session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Every schedule with its printers, whether the current time is inside its window, and its next event."""
    rows = (await session.execute(select(AvailabilitySchedule).order_by(AvailabilitySchedule.id))).scalars().all()
    return [await _out(session, s) for s in rows]


@router.post("/schedules", summary="Create an availability schedule", response_model=ScheduleOut, status_code=201,
             dependencies=[Depends(require_scope("settings:write"))])
async def create_schedule(body: ScheduleIn, session: AsyncSession = Depends(get_session)) -> dict:
    printers = await _load_printers(session, body.printer_ids)
    async with AsyncExitStack() as stack:
        await _locked(stack, [p.id for p in printers])
        row = AvailabilitySchedule(name=body.name, start_time=body.start_time, end_time=body.end_time,
                                   created_at=schedules.utcnow().isoformat())
        session.add(row)
        await session.flush()
        tz = await schedules.themis_zone(session)
        for p in printers:
            schedules.attach(p, row, tz, body.apply_now)
        await session.commit()
    queue_engine.wake()
    return await _out(session, row)


@router.patch("/schedules/{schedule_id}", summary="Update an availability schedule", response_model=ScheduleOut,
              dependencies=[Depends(require_scope("settings:write"))])
async def update_schedule(schedule_id: int, body: SchedulePatch, session: AsyncSession = Depends(get_session)) -> dict:
    row = await session.get(AvailabilitySchedule, schedule_id)
    if row is None:
        raise HTTPException(404, "Schedule not found")
    fields = body.model_dump(exclude_unset=True, exclude={"printer_ids", "apply_now"})
    for key, value in fields.items():
        if value is None:
            raise HTTPException(422, f"{key} cannot be null")
    start, end = fields.get("start_time", row.start_time), fields.get("end_time", row.end_time)
    if start == end:
        raise HTTPException(422, "start_time and end_time must differ")
    retimed = (start, end) != (row.start_time, row.end_time)

    current = await _printers_of(session, schedule_id)
    wanted = current if body.printer_ids is None else await _load_printers(session, body.printer_ids)
    current_ids, wanted_ids = {p.id for p in current}, {p.id for p in wanted}
    async with AsyncExitStack() as stack:
        await _locked(stack, list(current_ids | wanted_ids))
        for key, value in fields.items():
            setattr(row, key, value)
        tz = await schedules.themis_zone(session)
        for p in current:
            if p.id not in wanted_ids:
                schedules.detach(p)
        for p in wanted:
            if p.id not in current_ids:                # new here: only events from now on fire
                schedules.attach(p, row, tz, body.apply_now)
            elif retimed:                              # the window moved: same, but a paused schedule stays paused
                schedules.restamp(p, row, tz, body.apply_now)
            if schedules.is_off_schedule(p):           # a rename: the reason names the schedule
                p.queue_paused_reason = schedules.off_schedule_reason(row)
        await session.commit()
    queue_engine.wake()
    return await _out(session, row)


@router.delete("/schedules/{schedule_id}", summary="Delete an availability schedule", response_model=DeletedOut,
               dependencies=[Depends(require_scope("settings:write"))])
async def delete_schedule(schedule_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    """Unassigns its printers (each keeps its current queue on/off state) and deletes the schedule."""
    row = await session.get(AvailabilitySchedule, schedule_id)
    if row is None:
        raise HTTPException(404, "Schedule not found")
    printers = await _printers_of(session, schedule_id)
    async with AsyncExitStack() as stack:
        await _locked(stack, [p.id for p in printers])
        for p in printers:
            schedules.detach(p)
        await session.delete(row)
        await session.commit()
    queue_engine.wake()
    return {"deleted": schedule_id}


@router.post("/printers/{printer_id}/schedule/resume", summary="Resume a printer's paused availability schedule",
             response_model=ScheduleResumeOut, dependencies=[Depends(require_scope("printers:write"))])
async def resume_schedule(printer_id: PrinterId, body: ResumeIn, session: AsyncSession = Depends(get_session)) -> dict:
    """A person switching a scheduled printer's queue off pauses its schedule; this hands control back to it."""
    async with print_start.lock_for(printer_id):
        printer = await session.get(Printer, printer_id)
        if printer is None:
            raise HTTPException(404, "Printer not found")
        schedule = await session.get(AvailabilitySchedule, printer.schedule_id) if printer.schedule_id is not None else None
        if schedule is None:
            raise HTTPException(409, "This printer has no availability schedule")
        schedules.attach(printer, schedule, await schedules.themis_zone(session), body.apply_now)
        await session.commit()
    queue_engine.wake()
    return {"printer_id": printer.id, "schedule_id": schedule.id, "queue_on": bool(printer.queue_on),
            "schedule_paused": bool(printer.schedule_paused)}
