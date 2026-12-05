"""Response models for /api/v1/schedules (BIZ-403)."""
from __future__ import annotations

from typing import Literal

from .common import ApiModel


class ScheduleEventOut(ApiModel):
    kind: Literal["start", "end"]     # start = assigned printers' queue processing switches on; end = off
    at: str                           # UTC ISO instant


class ScheduleOut(ApiModel):
    id: int
    name: str
    start_time: str                   # "HH:MM" in the Themis timezone (queue_config.timezone)
    end_time: str                     # before start_time = runs past midnight (never equal to start_time)
    printer_ids: list[int]            # printers assigned (a printer has at most one schedule)
    available_now: bool               # the current time is inside the window
    next_event: ScheduleEventOut


class ScheduleResumeOut(ApiModel):
    printer_id: int
    schedule_id: int
    queue_on: bool
    schedule_paused: bool
