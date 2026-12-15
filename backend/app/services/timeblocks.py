"""Priority timeblocks (BIZ-402): recurring windows in which the queue claims long jobs first.

A block lists weekdays (0 = Monday) and a start/end time in the Themis timezone (`queue_config.timezone`, the same clock as availability schedules).
A block whose end is at or before its start wraps past midnight: "Mon 22:00-06:00" runs from Monday 22:00 to Tuesday 06:00,
so the weekday is the day the block STARTS. While a block is active, a job whose estimate is at least the block's
`long_job_minutes` is claimed ahead of queue order; short jobs keep their order behind it and still run when no long job fits.
A long job that runs past the block's end is fine (it was started while nobody was there to clear the bed)."""
from __future__ import annotations

from datetime import datetime, timedelta
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import EstimateStatus
from ..models import Job, Timeblock, UploadedFile
from . import schedules
from .scheduling import parse_hhmm


def is_active(block: Timeblock, now_local: datetime) -> bool:
    if not block.enabled or not block.days:
        return False
    s, e = parse_hhmm(block.start_time), parse_hhmm(block.end_time)
    minutes = now_local.hour * 60 + now_local.minute
    today = now_local.weekday()
    days = {int(d) for d in block.days}
    if s < e:
        return today in days and s <= minutes < e
    # Wraps midnight (or end == start: a full 24h from start): the late part belongs to today's block, the early part to
    # yesterday's.
    return (today in days and minutes >= s) or ((today - 1) % 7 in days and minutes < e)


def window(block: Timeblock, now_local: datetime) -> tuple[datetime, datetime]:
    """The start and end (in `now_local`'s timezone) of the occurrence of `block` that is active at `now_local`."""
    s, e = parse_hhmm(block.start_time), parse_hhmm(block.end_time)
    minutes = now_local.hour * 60 + now_local.minute
    day = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    if s >= e and minutes < e:                  # the early part of yesterday's wrapping block
        day -= timedelta(days=1)
    start = day + timedelta(minutes=s)
    end = day + timedelta(minutes=e) + (timedelta(days=1) if s >= e else timedelta())
    return start, end


def active_block(blocks: Iterable[Timeblock], now_local: datetime) -> Timeblock | None:
    """The active block at `now_local` (Themis timezone) with the lowest long-job threshold (the most generous boost), or None.
    Ties go to the lowest id."""
    live = [b for b in blocks if is_active(b, now_local)]
    return min(live, key=lambda b: (b.long_job_minutes, b.id)) if live else None


async def current(session: AsyncSession, now_local: datetime | None = None) -> Timeblock | None:
    if now_local is None:                       # the Themis timezone (Settings → Print defaults), as availability schedules use
        now_local = schedules.local_now(await schedules.themis_zone(session))
    return active_block((await session.execute(select(Timeblock))).scalars().all(), now_local)


async def job_seconds(session: AsyncSession, job: Job) -> int | None:
    """The job's estimated print time: its finished background test-slice estimate, else the plate estimate parsed from its
    file (the same choice the queue view makes)."""
    if job.estimate_status == EstimateStatus.DONE and job.estimate_seconds is not None:
        return job.estimate_seconds
    source = await session.get(UploadedFile, job.uploaded_file_id)
    plate = next((p for p in (source.plates or []) if p.get("plate_number") == job.plate_number), None) if source else None
    est = plate.get("estimated_time") if plate else None
    return int(est) if isinstance(est, (int, float)) else None


async def is_long(session: AsyncSession, job: Job, block: Timeblock) -> bool:
    """A job with no estimate is never boosted (it might be a two-minute calibration print)."""
    secs = await job_seconds(session, job)
    return secs is not None and secs >= block.long_job_minutes * 60
