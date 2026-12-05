"""Printer availability schedules (BIZ-403): the window maths, the events, and the queue engine firing them."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.models import AvailabilitySchedule, Printer, QueueConfig
from app.services import schedules
from tests.services.test_queue_ordering import cycle, engine, job_state, seed, world  # noqa: F401 (fixtures)

UTC = timezone.utc


def _sched(start="08:00", end="18:00", id=1, name="Day shift") -> AvailabilitySchedule:
    return AvailabilitySchedule(id=id, name=name, start_time=start, end_time=end, created_at="t")


def _utc(day: int, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 12, day, h, m, tzinfo=UTC)


@pytest.mark.parametrize("start,end,now,expected", [
    ("08:00", "18:00", "08:00", True),      # start inclusive
    ("08:00", "18:00", "17:59", True),
    ("08:00", "18:00", "18:00", False),     # end exclusive
    ("08:00", "18:00", "07:59", False),
    ("22:00", "06:00", "23:30", True),      # wraps midnight, evening side
    ("22:00", "06:00", "05:59", True),      # wraps midnight, morning side
    ("22:00", "06:00", "06:00", False),
    ("22:00", "06:00", "12:00", False),
])
def test_available_at(start, end, now, expected):
    assert schedules.available_at(start, end, _utc(1, now)) is expected


def test_latest_event_is_the_last_one_in_the_interval():
    s = _sched()
    assert schedules.latest_event(s, UTC, _utc(1, "09:00"), _utc(1, "17:00")) is None                 # nothing in between
    ev = schedules.latest_event(s, UTC, _utc(1, "09:00"), _utc(1, "18:00"))
    assert (ev.kind, ev.at) == ("end", _utc(1, "18:00"))                                             # upper bound inclusive
    assert schedules.latest_event(s, UTC, _utc(1, "18:00"), _utc(1, "18:00")) is None                # lower bound exclusive
    ev = schedules.latest_event(s, UTC, _utc(1, "09:00"), _utc(2, "08:30"))                          # end, then next start
    assert (ev.kind, ev.at) == ("start", _utc(2, "08:00"))


def test_catch_up_after_a_long_outage_lands_on_the_state_the_schedule_implies_now():
    ev = schedules.latest_event(_sched(), UTC, _utc(1, "09:00"), _utc(20, "19:00"))                  # weeks down
    assert (ev.kind, ev.at) == ("end", _utc(20, "18:00"))


def test_events_use_the_themis_timezone():
    tokyo = ZoneInfo("Asia/Tokyo")                                                                 # UTC+9, no DST
    nxt = schedules.next_event(_sched(), tokyo, _utc(1, "00:00"))                                    # 09:00 Tokyo
    assert (nxt.kind, nxt.at) == ("end", _utc(1, "09:00"))
    nxt = schedules.next_event(_sched(), tokyo, _utc(1, "09:00"))
    assert (nxt.kind, nxt.at) == ("start", _utc(1, "23:00"))                                         # 08:00 Tokyo next day


def test_neither_event_touches_a_safety_pause():
    s = _sched()
    p = Printer(schedule_id=1, queue_on=False, queue_paused_reason="Paused after 3 failed prints in a row")
    assert schedules.apply_state(p, s, True) is False and p.queue_on is False
    assert schedules.apply_state(p, s, False) is False                     # the end event keeps Themis's reason...
    assert p.queue_paused_reason == "Paused after 3 failed prints in a row"
    assert schedules.apply_state(p, s, True) is False and p.queue_on is False   # ...so the next start can't switch it back on


def test_restamp_moves_the_event_baseline_but_leaves_a_paused_schedule_paused():
    s = _sched()
    p = Printer(schedule_id=1, queue_on=True, queue_paused_reason=None, schedule_paused=True, schedule_last_event_at="old")
    schedules.restamp(p, s, UTC, enforce_now=True, now=_utc(1, "20:00"))
    assert (p.schedule_paused, p.queue_on, p.schedule_last_event_at) == (True, True, "old")
    p.schedule_paused = False
    schedules.restamp(p, s, UTC, enforce_now=True, now=_utc(1, "20:00"))
    assert (p.queue_on, p.queue_paused_reason) == (False, "Off schedule: Day shift")
    assert p.schedule_last_event_at == _utc(1, "20:00").isoformat()


def test_off_schedule_needs_a_schedule():
    p = Printer(schedule_id=None, queue_on=False, queue_paused_reason="Off schedule: Day shift")
    assert schedules.is_off_schedule(p) is False
    p.schedule_id = 1
    assert schedules.is_off_schedule(p) is True


def test_attach_only_enforces_the_current_window_when_asked():
    s = _sched()
    p = Printer(queue_on=True, queue_paused_reason=None, schedule_paused=True)
    schedules.attach(p, s, UTC, enforce_now=False, now=_utc(1, "20:00"))
    assert (p.schedule_id, p.schedule_paused, p.queue_on) == (1, False, True)
    assert p.schedule_last_event_at == _utc(1, "20:00").isoformat()
    schedules.attach(p, s, UTC, enforce_now=True, now=_utc(1, "20:00"))                              # outside the window
    assert (p.queue_on, p.queue_paused_reason) == (False, "Off schedule: Day shift")


def test_detach_drops_the_schedule_reason_but_leaves_the_queue_off():
    p = Printer(schedule_id=1, schedule_paused=False, queue_on=False, queue_paused_reason="Off schedule: Day shift")
    schedules.detach(p)
    assert (p.schedule_id, p.queue_on, p.queue_paused_reason) == (None, False, None)


# ── the queue engine ───────────────────────────────────────────────────────────


@pytest.fixture
def clock(monkeypatch):
    now = {"t": _utc(1, "07:00")}
    monkeypatch.setattr(schedules, "utcnow", lambda: now["t"])
    return now


async def _schedule(factory, printer_id=1, start="08:00", end="18:00", last=None, **printer) -> None:
    async with factory() as s:
        s.add(AvailabilitySchedule(id=1, name="Day shift", start_time=start, end_time=end, created_at="t"))
        p = await s.get(Printer, printer_id)
        p.schedule_id, p.schedule_last_event_at = 1, (last or _utc(1, "07:00")).isoformat()
        for k, v in printer.items():
            setattr(p, k, v)
        await s.commit()


async def _cycle_with_uploads(qe) -> None:
    """A queue pass plus the slice and upload tasks it spawned (a pre-sliced job starts through an upload task)."""
    import asyncio
    await qe._process_queue()
    tasks = [t for t in asyncio.all_tasks() if t.get_name().startswith(("slice-", "upload-"))]
    if tasks:
        await asyncio.gather(*tasks)


async def _printer(factory, pid=1) -> Printer:
    async with factory() as s:
        return await s.get(Printer, pid)


async def test_the_start_and_end_events_switch_the_queue(engine, world, session_factory, clock):
    (job,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    await _schedule(session_factory, queue_on=False, queue_paused_reason="Off schedule: Day shift")
    world.online = {1}

    await cycle(engine)                                                                  # 07:00: before the start event
    assert (await job_state(session_factory, job)).status == "sliced"                   # sliced ahead, not started

    clock["t"] = _utc(1, "08:00")
    await _cycle_with_uploads(engine)
    p = await _printer(session_factory)
    assert (p.queue_on, p.queue_paused_reason, p.schedule_last_event_at) == (True, None, _utc(1, "08:00").isoformat())
    assert (await job_state(session_factory, job)).status == "printing"

    clock["t"] = _utc(1, "18:00")
    await engine._availability_pass()
    p = await _printer(session_factory)
    assert (p.queue_on, p.queue_paused_reason) == (False, "Off schedule: Day shift")


async def test_an_event_fires_once_so_a_person_can_switch_the_queue_on_outside_the_window(engine, world, session_factory, clock):
    await seed(session_factory, {1: {}}, [])
    await _schedule(session_factory)
    clock["t"] = _utc(1, "18:30")
    await engine._availability_pass()
    assert (await _printer(session_factory)).queue_on is False
    async with session_factory() as s:                                                   # a person switches it back on
        (await s.get(Printer, 1)).queue_on = True
        await s.commit()
    clock["t"] = _utc(1, "19:00")
    await engine._availability_pass()
    assert (await _printer(session_factory)).queue_on is True                            # the end event already fired


async def test_a_paused_schedule_is_ignored(engine, world, session_factory, clock):
    await seed(session_factory, {1: {}}, [])
    await _schedule(session_factory, queue_on=False, schedule_paused=True)
    clock["t"] = _utc(1, "09:00")
    await engine._availability_pass()
    p = await _printer(session_factory)
    assert (p.queue_on, p.schedule_last_event_at) == (False, _utc(1, "07:00").isoformat())


async def test_a_start_event_does_not_override_a_safety_pause(engine, world, session_factory, clock):
    await seed(session_factory, {1: {}}, [])
    await _schedule(session_factory, queue_on=False, queue_paused_reason="Paused after 3 failed prints in a row")
    clock["t"] = _utc(1, "09:00")
    await engine._availability_pass()
    p = await _printer(session_factory)
    assert (p.queue_on, p.queue_paused_reason) == (False, "Paused after 3 failed prints in a row")
    assert p.schedule_last_event_at == _utc(1, "08:00").isoformat()                       # consumed, not retried


async def test_events_missed_while_down_are_caught_up_to_the_latest(engine, world, session_factory, clock):
    await seed(session_factory, {1: {}}, [])
    await _schedule(session_factory, queue_on=True)
    clock["t"] = _utc(3, "20:00")                                                         # down for two and a half days
    await engine._availability_pass()
    p = await _printer(session_factory)
    assert (p.queue_on, p.schedule_last_event_at) == (False, _utc(3, "18:00").isoformat())


async def test_the_schedule_uses_the_themis_timezone(engine, world, session_factory, clock):
    await seed(session_factory, {1: {}}, [])
    async with session_factory() as s:
        cfg = await s.get(QueueConfig, 1) or QueueConfig(id=1)
        cfg.timezone = "Asia/Tokyo"
        s.add(cfg)
        await s.commit()
    await _schedule(session_factory, queue_on=False, last=_utc(1, "00:00"))
    clock["t"] = _utc(1, "08:30")                                                         # 17:30 Tokyo: no event since 09:00 Tokyo
    await engine._availability_pass()
    assert (await _printer(session_factory)).queue_on is False
    clock["t"] = _utc(1, "09:00")                                                         # 18:00 Tokyo: the end event
    await engine._availability_pass()
    assert (await _printer(session_factory)).schedule_last_event_at == _utc(1, "09:00").isoformat()


async def test_a_person_pausing_the_printer_mid_pass_wins(engine, world, session_factory, clock, monkeypatch):
    await seed(session_factory, {1: {}}, [])
    await _schedule(session_factory, queue_on=False, queue_paused_reason="Off schedule: Day shift")
    clock["t"] = _utc(1, "09:00")
    real = engine._scheduled_printers

    async def read_then_someone_pauses(session):
        rows = await real(session)
        async with session_factory() as other:                                            # lands between the read and the write
            p = await other.get(Printer, 1)
            p.schedule_paused = True
            await other.commit()
        return rows

    monkeypatch.setattr(engine, "_scheduled_printers", read_then_someone_pauses)
    await engine._availability_pass()
    p = await _printer(session_factory)
    assert (p.queue_on, p.schedule_paused) == (False, True)


async def test_the_engine_wakes_for_the_next_event(engine, world, session_factory, clock):
    await seed(session_factory, {1: {}}, [])
    assert await engine._seconds_until_next_availability_event() == float("inf")
    await _schedule(session_factory)
    assert await engine._seconds_until_next_availability_event() == 3600.0                # 07:00 -> 08:00
    async with session_factory() as s:
        (await s.get(Printer, 1)).schedule_paused = True
        await s.commit()
    assert await engine._seconds_until_next_availability_event() == float("inf")


async def test_a_printer_never_stamped_starts_from_now_instead_of_replaying_old_events(engine, world, session_factory, clock):
    await seed(session_factory, {1: {}}, [])
    await _schedule(session_factory, queue_on=True)
    async with session_factory() as s:
        (await s.get(Printer, 1)).schedule_last_event_at = None
        await s.commit()
    clock["t"] = _utc(1, "20:00")
    await engine._availability_pass()
    p = await _printer(session_factory)
    assert (p.queue_on, p.schedule_last_event_at) == (True, _utc(1, "20:00").isoformat())


async def test_off_schedule_a_ready_printer_slices_ahead_but_starts_nothing(engine, world, session_factory, clock):
    (job,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    await _schedule(session_factory, queue_on=False, queue_paused_reason="Off schedule: Day shift")
    world.online = {1}

    await cycle(engine)                                                   # 07:00: off schedule
    assert (await job_state(session_factory, job)).status == "sliced"
    world.slicer.slice.assert_called_once()

    clock["t"] = _utc(1, "08:00")                                         # the start event: the sliced job starts
    await _cycle_with_uploads(engine)
    assert (await job_state(session_factory, job)).status == "printing"
    world.slicer.slice.assert_called_once()                               # not sliced again


async def test_a_queue_switched_off_by_hand_does_not_slice_ahead(engine, world, session_factory, clock):
    (job,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    await _schedule(session_factory, queue_on=False, schedule_paused=True)
    world.online = {1}
    await cycle(engine)
    assert (await job_state(session_factory, job)).status == "queued"
    world.slicer.slice.assert_not_called()


async def test_off_schedule_a_printer_slices_ahead_only_shortly_before_its_start(engine, world, session_factory, clock):
    (job,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    await _schedule(session_factory, queue_on=False, queue_paused_reason="Off schedule: Day shift", last=_utc(1, "05:00"))
    world.online = {1}
    clock["t"] = _utc(1, "06:59")                                         # 61 min before the start: the job stays free
    await cycle(engine)
    assert (await job_state(session_factory, job)).status == "queued"
    world.slicer.slice.assert_not_called()
    clock["t"] = _utc(1, "07:00")                                         # 60 min before
    await cycle(engine)
    assert (await job_state(session_factory, job)).status == "sliced"


async def test_off_schedule_a_printer_awaiting_plate_clear_does_not_slice_ahead(engine, world, session_factory, clock):
    (job,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    await _schedule(session_factory, queue_on=False, queue_paused_reason="Off schedule: Day shift", awaiting_plate_clear=True)
    world.online = {1}
    await cycle(engine)
    assert (await job_state(session_factory, job)).status == "queued"
    world.slicer.slice.assert_not_called()


async def test_a_person_switching_the_queue_on_mid_pass_wins_over_an_end_event(engine, world, session_factory, clock, monkeypatch):
    await seed(session_factory, {1: {}}, [])
    await _schedule(session_factory, queue_on=True, last=_utc(1, "09:00"))
    clock["t"] = _utc(1, "18:00")                                         # the end event
    real = engine._scheduled_printers

    async def read_then_someone_edits(session):
        rows = await real(session)
        async with session_factory() as other:
            p = await other.get(Printer, 1)
            p.queue_paused_reason = "Paused after 3 failed prints in a row"
            p.queue_on = False
            await other.commit()
        return rows

    monkeypatch.setattr(engine, "_scheduled_printers", read_then_someone_edits)
    await engine._availability_pass()
    p = await _printer(session_factory)
    assert (p.queue_on, p.queue_paused_reason) == (False, "Paused after 3 failed prints in a row")
