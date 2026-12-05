"""Printer availability schedules (BIZ-403; replaces BIZ-167 quiet hours).

A schedule is a daily window in which assigned printers take queue work: start "HH:MM" .. end "HH:MM" in the Themis timezone
(`queue_config.timezone`), wrapping midnight when end < start. It is a set of discrete events, not a continuously enforced state:
the start event turns an assigned printer's queue processing on, the end event turns it off, each once, at its time. Between
events the printer is whatever the last event or a person set:

* a person switching queue processing OFF pauses that printer's schedule (it never re-adds itself); resuming is explicit;
* a person switching it ON outside the window is allowed (the UI says so); it stays on until the next event;
* a printer paused by Themis for a safety reason (e.g. failed prints in a row) is not switched back on by a start event;
* events missed while Themis was down are caught up at startup: only the latest one matters (they alternate), so the printer ends
  in the state its schedule implies.

Each printer stores the time of the last event applied to it (`schedule_last_event_at`, UTC); assigning, resuming or editing the
window sets it to "now", so only later events fire (unless the person chose to enforce the current window immediately)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AvailabilitySchedule, Printer, QueueConfig
from .scheduling import parse_hhmm

OFF_SCHEDULE_PREFIX = "Off schedule"
_CATCH_UP_DAYS = 2           # events are daily: the latest one is always within the last day


def zone(name: str | None) -> tzinfo:
    try:
        return ZoneInfo(name) if name else timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def valid_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


async def themis_zone(session: AsyncSession) -> tzinfo:
    cfg = await session.get(QueueConfig, 1)
    return zone(cfg.timezone if cfg is not None else None)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def local_now(tz: tzinfo, now_utc: datetime | None = None) -> datetime:
    return (now_utc or utcnow()).astimezone(tz)


def available_at(start_time: str, end_time: str, local: datetime) -> bool:
    """True when `local` falls in [start, end); a window with end < start wraps midnight."""
    s, e = parse_hhmm(start_time), parse_hhmm(end_time)
    m = local.hour * 60 + local.minute
    return s <= m < e if s < e else (m >= s or m < e)


@dataclass(frozen=True)
class Event:
    kind: str            # "start" (queue on) | "end" (queue off)
    at: datetime         # UTC

    @property
    def queue_on(self) -> bool:
        return self.kind == "start"


def _events_on(day: date, start_time: str, end_time: str, tz: tzinfo) -> list[Event]:
    out = []
    for kind, hhmm in (("start", start_time), ("end", end_time)):
        m = parse_hhmm(hhmm)
        local = datetime.combine(day, time(m // 60, m % 60), tzinfo=tz)
        out.append(Event(kind, local.astimezone(timezone.utc)))
    return out


def _events_around(start_time: str, end_time: str, tz: tzinfo, a: datetime, b: datetime) -> list[Event]:
    first, last = a.astimezone(tz).date() - timedelta(days=1), b.astimezone(tz).date() + timedelta(days=1)
    events: list[Event] = []
    day = first
    while day <= last:
        events.extend(_events_on(day, start_time, end_time, tz))
        day += timedelta(days=1)
    return events


def off_intervals(schedule: AvailabilitySchedule, tz: tzinfo, a: datetime, b: datetime) -> list[tuple[datetime, datetime]]:
    """The parts of [a, b) outside the schedule's window (BIZ-397's forecast shows them as unavailable)."""
    events = sorted((e for e in _events_around(schedule.start_time, schedule.end_time, tz, a, b) if a < e.at < b),
                    key=lambda e: e.at)
    out: list[tuple[datetime, datetime]] = []
    off_since = None if available_at(schedule.start_time, schedule.end_time, local_now(tz, a)) else a
    for e in events:
        if e.kind == "end" and off_since is None:
            off_since = e.at
        elif e.kind == "start" and off_since is not None:
            out.append((off_since, e.at))
            off_since = None
    if off_since is not None:
        out.append((off_since, b))
    return out


def latest_event(schedule: AvailabilitySchedule, tz: tzinfo, after: datetime, upto: datetime) -> Event | None:
    """The last event in (after, upto], or None."""
    after = max(after, upto - timedelta(days=_CATCH_UP_DAYS))
    hits = [e for e in _events_around(schedule.start_time, schedule.end_time, tz, after, upto) if after < e.at <= upto]
    return max(hits, key=lambda e: e.at) if hits else None


def next_event(schedule: AvailabilitySchedule, tz: tzinfo, now: datetime) -> Event:
    return min((e for e in _events_around(schedule.start_time, schedule.end_time, tz, now, now + timedelta(days=1))
                if e.at > now), key=lambda e: e.at)


SLICE_AHEAD = timedelta(minutes=60)   # an online off-schedule printer slices its next job only this close to its start


async def slice_ahead_due(session: AsyncSession, printer: Printer, now: datetime | None = None) -> bool:
    """An off-schedule printer's next start event is within SLICE_AHEAD (earlier, it would hold a job others could print)."""
    if printer.schedule_id is None:
        return False
    schedule = await session.get(AvailabilitySchedule, printer.schedule_id)
    if schedule is None:
        return False
    now = now or utcnow()
    nxt = next_event(schedule, await themis_zone(session), now)
    return nxt.kind == "start" and nxt.at - now <= SLICE_AHEAD


def is_off_schedule(printer: Printer) -> bool:
    """Queue off because its schedule's end event switched it off (it still slices ahead, as quiet hours did)."""
    return (printer.schedule_id is not None and not printer.queue_on
            and (printer.queue_paused_reason or "").startswith(OFF_SCHEDULE_PREFIX))


def is_safety_paused(printer: Printer) -> bool:
    """Queue off for a reason Themis set other than this schedule (a start event leaves such a printer off)."""
    return not printer.queue_on and bool(printer.queue_paused_reason) and \
        not printer.queue_paused_reason.startswith(OFF_SCHEDULE_PREFIX)


def event_values(printer: Printer, schedule: AvailabilitySchedule, queue_on: bool) -> dict[str, object] | None:
    """The queue fields a schedule event sets on this printer, or None when it is left alone (a safety pause stands)."""
    if is_safety_paused(printer):
        return None                     # Themis paused it (e.g. failed prints in a row): neither event touches it
    if queue_on:
        return {"queue_on": True, "queue_paused_reason": None}
    return {"queue_on": False, "queue_paused_reason": off_schedule_reason(schedule)}


def off_schedule_reason(schedule: AvailabilitySchedule) -> str:
    return f"{OFF_SCHEDULE_PREFIX}: {schedule.name}"[:255]


def apply_state(printer: Printer, schedule: AvailabilitySchedule, queue_on: bool) -> bool:
    """Set the printer's queue processing as a schedule event would. False = left alone (a safety pause stands)."""
    values = event_values(printer, schedule, queue_on)
    for key, value in (values or {}).items():
        setattr(printer, key, value)
    return values is not None


def attach(printer: Printer, schedule: AvailabilitySchedule, tz: tzinfo, enforce_now: bool, now: datetime | None = None) -> None:
    """Assign / resume / re-time: only later events fire, unless `enforce_now` applies the current window immediately."""
    now = now or utcnow()
    printer.schedule_id, printer.schedule_paused = schedule.id, False
    printer.schedule_last_event_at = now.isoformat()
    if enforce_now:
        apply_state(printer, schedule, available_at(schedule.start_time, schedule.end_time, local_now(tz, now)))


def restamp(printer: Printer, schedule: AvailabilitySchedule, tz: tzinfo, enforce_now: bool, now: datetime | None = None) -> None:
    """The window of a printer's current schedule moved: only later events fire (a paused schedule stays paused)."""
    if printer.schedule_paused:
        return
    now = now or utcnow()
    printer.schedule_last_event_at = now.isoformat()
    if enforce_now:
        apply_state(printer, schedule, available_at(schedule.start_time, schedule.end_time, local_now(tz, now)))


def detach(printer: Printer) -> None:
    printer.schedule_id, printer.schedule_paused, printer.schedule_last_event_at = None, False, None
    if not printer.queue_on and (printer.queue_paused_reason or "").startswith(OFF_SCHEDULE_PREFIX):
        printer.queue_paused_reason = None          # the reason no longer applies; the queue stays off until someone turns it on
