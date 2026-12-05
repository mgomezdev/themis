"""Response models for /api/v1/timeblocks (BIZ-402)."""
from __future__ import annotations

from .common import ApiModel


class TimeblockOut(ApiModel):
    id: int
    name: str
    days: list[int]            # 0 = Monday … 6 = Sunday; the day the block starts
    start_time: str            # "HH:MM", Themis timezone (queue_config.timezone)
    end_time: str              # at or before start_time = runs past midnight into the next day
    long_job_minutes: int      # a job estimated at this many minutes or more is claimed first while the block is active
    enabled: bool
    active: bool               # the block the queue is applying right now (at most one is)


class TimeblockStatusOut(ApiModel):
    """The block the queue applies now (the active one with the lowest threshold), or null."""
    active: TimeblockOut | None
