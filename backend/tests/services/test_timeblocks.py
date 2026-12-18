"""Priority timeblocks (BIZ-402): when a block is active, and what the queue does with it."""
from datetime import datetime, timedelta, timezone

import pytest

from app.models import Job, Timeblock, UploadedFile
from app.services import timeblocks
from tests.services.test_queue_ordering import PETG  # noqa: F401 (fixtures)
from tests.queue_world import cycle, engine, job_state, seed, world  # noqa: F401 (fixtures)

ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]


def _block(days=ALL_DAYS, start="22:00", end="06:00", minutes=240, enabled=True, id=1) -> Timeblock:
    return Timeblock(id=id, name="Overnight", days=days, start_time=start, end_time=end, long_job_minutes=minutes,
                     enabled=enabled, created_at="t")


def _at(weekday: int, hhmm: str) -> datetime:
    """A local datetime on the given weekday (0 = Monday) — 2026-11-30 is a Monday."""
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 11, 30, h, m) + timedelta(days=weekday)


@pytest.mark.parametrize("days,start,end,now,expected", [
    ([0], "09:00", "17:00", (0, "09:00"), True),       # start inclusive
    ([0], "09:00", "17:00", (0, "17:00"), False),      # end exclusive
    ([0], "09:00", "17:00", (1, "10:00"), False),      # another day
    ([0], "22:00", "06:00", (0, "23:30"), True),       # wraps: evening of the start day
    ([0], "22:00", "06:00", (1, "05:59"), True),       # wraps: early morning belongs to the day before
    ([0], "22:00", "06:00", (0, "05:59"), False),      # Monday early morning is Sunday's block, and Sunday isn't listed
    ([6], "22:00", "06:00", (0, "01:00"), True),       # Sunday's block runs into Monday (week wraps)
    ([0], "08:00", "08:00", (1, "07:59"), True),       # start == end: a full 24h from start
    ([0], "08:00", "08:00", (1, "08:00"), False),
])
def test_is_active(days, start, end, now, expected):
    assert timeblocks.is_active(_block(days=days, start=start, end=end), _at(*now)) is expected


def test_a_disabled_block_is_never_active():
    assert timeblocks.is_active(_block(start="00:00", end="00:00", enabled=False), _at(0, "12:00")) is False


def test_the_active_block_with_the_lowest_threshold_applies():
    blocks = [_block(id=1, minutes=300, start="00:00", end="00:00"), _block(id=2, minutes=120, start="00:00", end="00:00"),
              _block(id=3, minutes=60, days=[3])]
    assert timeblocks.active_block(blocks, _at(0, "12:00")).id == 2
    assert timeblocks.active_block([_block(days=[3])], _at(0, "12:00")) is None


async def test_job_seconds_prefers_the_slice_estimate_then_the_plate_estimate(session_factory):
    async with session_factory() as s:
        f = UploadedFile(original_filename="a.3mf", stored_path="/x", uploaded_at="t",
                         plates=[{"plate_number": 1, "estimated_time": 3600}, {"plate_number": 2, "estimated_time": 7200}])
        s.add(f)
        await s.flush()
        a = Job(uploaded_file_id=f.id, plate_number=2, status="queued", created_at="t", updated_at="t")
        b = Job(uploaded_file_id=f.id, plate_number=1, status="queued", created_at="t", updated_at="t", estimate_seconds=99,
                estimate_status="done")
        pending = Job(uploaded_file_id=f.id, plate_number=2, status="queued", created_at="t", updated_at="t", estimate_seconds=5,
                      estimate_status="pending")
        c = Job(uploaded_file_id=f.id, plate_number=3, status="queued", created_at="t", updated_at="t")
        s.add_all([a, b, c, pending])
        await s.flush()
        assert await timeblocks.job_seconds(s, a) == 7200        # its own plate, not plate 1
        assert await timeblocks.job_seconds(s, b) == 99
        assert await timeblocks.job_seconds(s, pending) == 7200    # an unfinished estimate isn't used
        assert await timeblocks.job_seconds(s, c) is None
        assert await timeblocks.is_long(s, c, _block(minutes=1)) is False    # no estimate: never boosted
        assert await timeblocks.is_long(s, a, _block(minutes=120)) is True   # threshold inclusive
        assert await timeblocks.is_long(s, a, _block(minutes=121)) is False


# ── queue engine ────────────────────────────────────────────────────────────

async def _estimates(factory, seconds: dict[int, int]) -> None:
    async with factory() as s:
        for job_id, secs in seconds.items():
            job = await s.get(Job, job_id)
            job.estimate_seconds, job.estimate_status = secs, "done"
        await s.commit()


async def _active_block_now(factory, minutes=240, enabled=True) -> None:
    now = datetime.now(timezone.utc)          # the Themis timezone defaults to UTC
    async with factory() as s:
        s.add(Timeblock(name="Overnight", days=ALL_DAYS, start_time=(now - timedelta(minutes=30)).strftime("%H:%M"),
                        end_time=(now + timedelta(minutes=30)).strftime("%H:%M"), long_job_minutes=minutes, enabled=enabled,
                        created_at=datetime.now(timezone.utc).isoformat()))
        await s.commit()


async def test_inside_an_active_block_a_long_job_is_claimed_ahead_of_a_shorter_one(engine, world, session_factory):
    short, long_ = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}])
    await _estimates(session_factory, {short: 1800, long_: 6 * 3600})
    await _active_block_now(session_factory)
    world.online = {1}

    await cycle(engine)

    assert (await job_state(session_factory, long_)).status == "printing"
    assert (await job_state(session_factory, short)).status == "queued"


@pytest.mark.parametrize("enabled", [False, None])
async def test_without_an_active_block_queue_order_holds(engine, world, session_factory, enabled):
    short, long_ = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}])
    await _estimates(session_factory, {short: 1800, long_: 6 * 3600})
    if enabled is not None:
        await _active_block_now(session_factory, enabled=enabled)
    world.online = {1}

    await cycle(engine)

    assert (await job_state(session_factory, short)).status == "printing"
    assert (await job_state(session_factory, long_)).status == "queued"


async def test_a_short_job_still_runs_when_no_long_job_fits_the_printer(engine, world, session_factory):
    """Deprioritized, not blocked: the long job wants PETG the printer doesn't have, so the short one runs."""
    short, long_ = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]},
                                                         {"position": 2.0, "printers": [1], "type": "PETG"}])
    await _estimates(session_factory, {short: 1800, long_: 6 * 3600})
    await _active_block_now(session_factory)
    world.online = {1}

    await cycle(engine)

    assert (await job_state(session_factory, short)).status == "printing"
    lj = await job_state(session_factory, long_)
    assert (lj.status, lj.block_reason) == ("queued", None)


async def test_long_jobs_keep_queue_order_among_themselves(engine, world, session_factory):
    short, first_long, second_long = await seed(session_factory, {1: {}}, [
        {"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}, {"position": 3.0, "printers": [1]}])
    await _estimates(session_factory, {short: 60, first_long: 5 * 3600, second_long: 9 * 3600})
    await _active_block_now(session_factory)
    world.online = {1}

    await cycle(engine)

    assert (await job_state(session_factory, first_long)).status == "printing"
    assert (await job_state(session_factory, second_long)).status == "queued"


@pytest.mark.parametrize("why", ["slice_failed_here", "blocked"])
async def test_a_long_job_that_cannot_run_here_does_not_stop_the_short_ones(engine, world, session_factory, why):
    """Head-of-line blocking applies at the long job's real queue position, not ahead of every short job."""
    short, long_ = await seed(session_factory, {1: {}}, [
        {"position": 1.0, "printers": [1]},
        {"position": 50.0, "printers": [1], "failed": {1: "slicer said no"} if why == "slice_failed_here" else {}}])
    await _estimates(session_factory, {short: 1800, long_: 6 * 3600})
    if why == "blocked":
        async with session_factory() as s:
            (await s.get(Job, long_)).status = "blocked"
            await s.commit()
    await _active_block_now(session_factory)
    world.online = {1}

    await cycle(engine)
    await cycle(engine)

    assert (await job_state(session_factory, short)).status == "printing"


async def test_overlapping_blocks_use_the_lowest_threshold(engine, world, session_factory):
    short, medium = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}])
    await _estimates(session_factory, {short: 600, medium: 3 * 3600})
    await _active_block_now(session_factory, minutes=6 * 60)      # alone, the 3 h job would not count as long
    await _active_block_now(session_factory, minutes=2 * 60)
    world.online = {1}

    await cycle(engine)

    assert (await job_state(session_factory, medium)).status == "printing"


@pytest.mark.parametrize("now, start, end, expect", [
    ("2026-12-01T23:30", "22:00", "06:00", ("2026-12-01T22:00", "2026-12-02T06:00")),   # late part of a wrapping block
    ("2026-12-02T03:00", "22:00", "06:00", ("2026-12-01T22:00", "2026-12-02T06:00")),   # early part: started yesterday
    ("2026-12-01T10:00", "09:00", "17:00", ("2026-12-01T09:00", "2026-12-01T17:00")),
    ("2026-12-01T10:00", "08:00", "08:00", ("2026-12-01T08:00", "2026-12-02T08:00")),   # end == start: a full day
])
def test_window_is_the_occurrence_active_now(now, start, end, expect):
    from datetime import datetime
    from app.models import Timeblock
    from app.services.timeblocks import window
    block = Timeblock(name="b", days=list(range(7)), start_time=start, end_time=end, long_job_minutes=60, enabled=True)
    got = window(block, datetime.fromisoformat(now))
    assert tuple(d.isoformat(timespec="minutes") for d in got) == expect
