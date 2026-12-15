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
    """The block the queue applies now (the active one with the lowest threshold), or null; while one is active, when this
    occurrence started and ends, and the waiting jobs it sorts: `long_waiting` start first, `short_waiting` wait behind them
    (jobs with no estimate count as short)."""
    active: TimeblockOut | None
    starts_at: str | None = None     # ISO-8601 with the Themis timezone's offset
    ends_at: str | None = None
    long_waiting: int = 0
    short_waiting: int = 0
