"""Priority timeblocks (BIZ-402): named recurring windows in which the queue claims long jobs first. Fleet-wide."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import require_scope
from ...database import get_session
from ...enums import JobStatus
from ...models import Job, Project, Timeblock
from ...services import schedules, scheduling, timeblocks
from ...services.queue_engine import queue_engine
from ..schemas.common import DeletedOut
from ..schemas.timeblocks import TimeblockOut, TimeblockStatusOut

router = APIRouter(prefix="/api/v1/timeblocks", tags=["timeblocks"])

Weekday = Annotated[int, Field(ge=0, le=6)]


def _hhmm(v: str | None) -> str | None:
    if v is not None:
        scheduling.parse_hhmm(v)          # ValueError -> 422
    return v


class TimeblockIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    days: list[Weekday] = Field(min_length=1, description="Weekdays the block starts on, 0 = Monday … 6 = Sunday")
    start_time: str = Field(description="HH:MM, Themis timezone (Settings → Print defaults)")
    end_time: str = Field(description="HH:MM; before start_time runs past midnight, equal to it = all day")
    long_job_minutes: int = Field(240, ge=1, le=10080)
    enabled: bool = True

    _times = field_validator("start_time", "end_time")(_hhmm)


class TimeblockPatch(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str | None = Field(None, min_length=1, max_length=80)
    days: list[Weekday] | None = Field(None, min_length=1)
    start_time: str | None = None
    end_time: str | None = None
    long_job_minutes: int | None = Field(None, ge=1, le=10080)
    enabled: bool | None = None

    _times = field_validator("start_time", "end_time")(_hhmm)


def _out(b: Timeblock, active: Timeblock | None) -> dict:
    return {"id": b.id, "name": b.name, "days": sorted(int(d) for d in b.days), "start_time": b.start_time,
            "end_time": b.end_time, "long_job_minutes": b.long_job_minutes, "enabled": bool(b.enabled),
            "active": active is not None and active.id == b.id}


async def _all(session: AsyncSession) -> list[Timeblock]:
    return list((await session.execute(select(Timeblock).order_by(Timeblock.id))).scalars().all())


@router.get("", summary="List priority timeblocks", response_model=list[TimeblockOut],
            dependencies=[Depends(require_scope("settings:read"))])
async def list_timeblocks(session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Every timeblock, with `active` marking the one the queue applies now."""
    rows = await _all(session)
    active = timeblocks.active_block(rows, schedules.local_now(await schedules.themis_zone(session)))
    return [_out(b, active) for b in rows]


@router.get("/active", summary="The timeblock the queue applies now", response_model=TimeblockStatusOut,
            dependencies=[Depends(require_scope("queue:read"))])
async def active_timeblock(session: AsyncSession = Depends(get_session)) -> dict:
    """The active block with the lowest long-job threshold, or null (the queue view shows it), with this occurrence's start and
    end and how many waiting jobs it puts first (long) or behind (short)."""
    now_local = schedules.local_now(await schedules.themis_zone(session))
    active = timeblocks.active_block(await _all(session), now_local)
    if active is None:
        return {"active": None}
    starts, ends = timeblocks.window(active, now_local)
    waiting = (await session.execute(
        select(Job).outerjoin(Project, Project.id == Job.project_id)
        .where(Job.status == JobStatus.QUEUED, Job.queue_position.is_not(None))
        .where(or_(Job.not_before.is_(None), Job.not_before <= schedules.utcnow().isoformat()))      # as the claim: due jobs only
        .where(or_(Job.project_id.is_(None), Project.stage == "queued")))).scalars().all()
    long_count = sum([await timeblocks.is_long(session, j, active) for j in waiting])
    return {"active": _out(active, active), "starts_at": starts.isoformat(), "ends_at": ends.isoformat(),
            "long_waiting": long_count, "short_waiting": len(waiting) - long_count}


@router.post("", summary="Create a priority timeblock", response_model=TimeblockOut, status_code=201,
             dependencies=[Depends(require_scope("settings:write"))])
async def create_timeblock(body: TimeblockIn, session: AsyncSession = Depends(get_session)) -> dict:
    row = Timeblock(**body.model_dump(), created_at=datetime.now(timezone.utc).isoformat())
    row.days = sorted(set(body.days))
    session.add(row)
    await session.commit()
    queue_engine.wake()
    return _out(row, timeblocks.active_block(await _all(session), schedules.local_now(await schedules.themis_zone(session))))


@router.patch("/{block_id}", summary="Update a priority timeblock", response_model=TimeblockOut,
              dependencies=[Depends(require_scope("settings:write"))])
async def update_timeblock(block_id: int, body: TimeblockPatch, session: AsyncSession = Depends(get_session)) -> dict:
    row = await session.get(Timeblock, block_id)
    if row is None:
        raise HTTPException(404, "Timeblock not found")
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is None:
            raise HTTPException(422, f"{key} cannot be null")
        setattr(row, key, sorted(set(value)) if key == "days" else value)
    await session.commit()
    queue_engine.wake()
    return _out(row, timeblocks.active_block(await _all(session), schedules.local_now(await schedules.themis_zone(session))))


@router.delete("/{block_id}", summary="Delete a priority timeblock", response_model=DeletedOut,
               dependencies=[Depends(require_scope("settings:write"))])
async def delete_timeblock(block_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    row = await session.get(Timeblock, block_id)
    if row is None:
        raise HTTPException(404, "Timeblock not found")
    await session.delete(row)
    await session.commit()
    queue_engine.wake()
    return {"deleted": block_id}
