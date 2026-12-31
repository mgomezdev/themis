"""Fleet timeline forecast (BIZ-397): lanes, placement, unavailable time."""
from datetime import datetime, timedelta, timezone

from app.models import AvailabilitySchedule, Job, Printer, Project
from app.services import forecast
from tests.queue_world import seed

UTC = timezone.utc
NOW = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)


def _t(hhmm: str, day: int = 1) -> str:
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 12, day, h, m, tzinfo=UTC).isoformat()


async def _edit(factory, model, id, **values):
    async with factory() as s:
        row = await s.get(model, id)
        for k, v in values.items():
            setattr(row, k, v)
        await s.commit()


async def _build(factory, live=None):
    async with factory() as s:
        return await forecast.build(s, NOW, live or (lambda pid: {"remaining_time": 0}))


def _lane(out, pid):
    return next(ln for ln in out["lanes"] if ln["printer_id"] == pid)


async def test_jobs_fill_the_printer_that_can_start_them_soonest(session_factory):
    a, b, c = await seed(session_factory, {1: {}, 2: {}}, [
        {"position": 1.0, "printers": [1, 2]}, {"position": 2.0, "printers": [1, 2]}, {"position": 3.0, "printers": [1]}])
    await _edit(session_factory, Job, a, estimate_seconds=7200)
    await _edit(session_factory, Job, b, estimate_seconds=3600)
    await _edit(session_factory, Job, c, estimate_seconds=1800, estimate_status="done")
    out = await _build(session_factory)
    one, two = _lane(out, 1)["items"], _lane(out, 2)["items"]
    assert [(i["job_id"], i["start"], i["end"]) for i in one] == [(a, _t("07:00"), _t("09:00")), (c, _t("09:00"), _t("09:30"))]
    assert [(i["job_id"], i["start"], i["end"]) for i in two] == [(b, _t("07:00"), _t("08:00"))]
    assert all(i["draggable"] and not i["estimated"] for i in one + two)


async def test_a_job_without_an_estimate_gets_a_placeholder_marked_estimated(session_factory):
    (j,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    (item,) = _lane(await _build(session_factory), 1)["items"]
    assert (item["job_id"], item["end"], item["estimated"]) == (j, _t("08:00"), True)


async def test_the_printing_job_holds_its_lane_for_its_remaining_time_and_is_not_draggable(session_factory):
    p, q = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}])
    await _edit(session_factory, Job, p, status="printing", assigned_printer_id=1, queue_position=None)
    await _edit(session_factory, Job, q, estimate_seconds=600)
    items = _lane(await _build(session_factory, lambda pid: {"remaining_time": 30}), 1)["items"]
    assert [(i["job_id"], i["end"], i["draggable"]) for i in items] == [(p, _t("07:30"), False), (q, _t("07:40"), True)]


async def test_off_schedule_time_is_unavailable_and_a_start_waits_for_the_window(session_factory):
    (j,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    async with session_factory() as s:
        s.add(AvailabilitySchedule(id=1, name="Day", start_time="08:00", end_time="18:00", created_at="t"))
        await s.commit()
    await _edit(session_factory, Printer, 1, schedule_id=1, queue_on=False, queue_paused_reason="Off schedule: Day")
    lane = _lane(await _build(session_factory), 1)
    assert lane["unavailable"][:2] == [{"start": _t("07:00"), "end": _t("08:00"), "reason": "Off schedule: Day"},
                                       {"start": _t("18:00"), "end": _t("08:00", 2), "reason": "Off schedule: Day"}]
    assert lane["items"][0]["start"] == _t("08:00")


async def test_a_queue_switched_off_by_hand_takes_nothing(session_factory):
    (j,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    await _edit(session_factory, Printer, 1, queue_on=False)
    out = await _build(session_factory)
    assert _lane(out, 1)["items"] == [] and _lane(out, 1)["unavailable"][0]["reason"] == "Queue switched off"
    assert [u["job_id"] for u in out["unplaced"]] == [j]


async def test_a_planned_job_goes_to_its_planned_printer(session_factory):
    (j,) = await seed(session_factory, {1: {}, 2: {}}, [{"position": 1.0, "printers": [1, 2]}])
    await _edit(session_factory, Job, j, planned_printer_id=2)
    out = await _build(session_factory)
    assert _lane(out, 1)["items"] == []
    (item,) = _lane(out, 2)["items"]
    assert (item["job_id"], item["planned"]) == (j, True)


async def test_not_before_and_slice_failed_are_respected(session_factory):
    a, b = await seed(session_factory, {1: {}, 2: {}}, [
        {"position": 1.0, "printers": [1, 2], "failed": {1: "boom"}}, {"position": 2.0, "printers": [1]}])
    await _edit(session_factory, Job, b, not_before=(NOW + timedelta(hours=3)).isoformat())
    out = await _build(session_factory)
    assert [i["job_id"] for i in _lane(out, 2)["items"]] == [a]
    assert [(i["job_id"], i["start"]) for i in _lane(out, 1)["items"]] == [(b, _t("10:00"))]


async def test_offline_printers_are_flagged(session_factory):
    await seed(session_factory, {1: {}}, [])
    assert _lane(await _build(session_factory, lambda pid: None), 1)["online"] is False


async def test_a_sliced_job_goes_first_on_its_printer_and_cannot_be_dragged(session_factory):
    a, b = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}])
    await _edit(session_factory, Job, b, status="sliced", assigned_printer_id=1)
    items = _lane(await _build(session_factory), 1)["items"]
    assert [(i["job_id"], i["draggable"]) for i in items] == [(b, False), (a, True)]


async def test_jobs_of_a_project_still_being_planned_are_left_out(session_factory):
    a, b = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}])
    async with session_factory() as s:
        s.add(Project(id=1, name="Draft", stage="planning", created_at="t", updated_at="t"))
        await s.commit()
    await _edit(session_factory, Job, a, project_id=1)
    out = await _build(session_factory)
    assert [i["job_id"] for i in _lane(out, 1)["items"]] == [b]


async def test_a_running_job_without_live_time_uses_its_estimate_and_is_not_marked_estimated(session_factory):
    (p,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    await _edit(session_factory, Job, p, status="printing", assigned_printer_id=1, queue_position=None, estimate_seconds=1800, estimate_status="done")
    (item,) = _lane(await _build(session_factory), 1)["items"]
    assert (item["end"], item["estimated"]) == (_t("07:30"), False)


async def test_a_blocked_job_is_placed_and_movable(session_factory):
    (a,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    await _edit(session_factory, Job, a, status="blocked")
    (item,) = _lane(await _build(session_factory), 1)["items"]
    assert (item["job_id"], item["draggable"]) == (a, True)


PLA = [{"slot": 0, "type": "PLA", "color": "#FFFFFF"}]
PETG = [{"slot": 0, "type": "PETG", "color": "#FFFFFF"}]


async def test_a_job_goes_only_to_a_printer_whose_loaded_filament_fits(session_factory):
    (j,) = await seed(session_factory, {1: {"loaded": PLA}, 2: {"loaded": PETG}},
                      [{"position": 1.0, "printers": [1, 2], "type": "PETG", "color": "#FFFFFF"}])
    out = await _build(session_factory)
    assert _lane(out, 1)["items"] == [] and [i["job_id"] for i in _lane(out, 2)["items"]] == [j]


async def test_a_job_goes_only_to_a_printer_whose_bed_holds_the_plate(session_factory):
    (j,) = await seed(session_factory, {1: {}, 2: {}}, [{"position": 1.0, "printers": [1, 2]}])
    await _edit(session_factory, Printer, 1, bed_x_mm=180, bed_y_mm=180)
    await _edit(session_factory, Printer, 2, bed_x_mm=300, bed_y_mm=300)
    await _edit(session_factory, Job, j, min_bed_mm={"x": 250, "y": 250})
    out = await _build(session_factory)
    assert _lane(out, 1)["items"] == [] and [i["job_id"] for i in _lane(out, 2)["items"]] == [j]


async def test_a_job_no_printer_fits_is_unplaced_with_the_reason(session_factory):
    a, b = await seed(session_factory, {1: {"loaded": PLA}}, [
        {"position": 1.0, "printers": [1], "type": "PETG", "color": "#FFFFFF"}, {"position": 2.0, "printers": [1]}])
    out = await _build(session_factory)
    assert out["unplaced"] == [{"job_id": a, "name": "a.3mf · plate 1",
                                "reason": "No available printer has a bed or loaded filament that fits it"}]
    assert [i["job_id"] for i in _lane(out, 1)["items"]] == [b]          # the next job is not held up behind it


async def _block(factory, start="06:00", end="12:00", minutes=120):
    from app.models import Timeblock
    async with factory() as s:
        s.add(Timeblock(name="Overnight", days=[0, 1, 2, 3, 4, 5, 6], start_time=start, end_time=end, long_job_minutes=minutes,
                        enabled=True, created_at=NOW.isoformat()))
        await s.commit()


async def test_inside_a_priority_timeblock_a_long_job_starts_before_an_earlier_short_one(session_factory):
    short, long_ = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}])
    await _edit(session_factory, Job, short, estimate_seconds=1800, estimate_status="done")
    await _edit(session_factory, Job, long_, estimate_seconds=3 * 3600, estimate_status="done")
    before = [i["job_id"] for i in _lane(await _build(session_factory), 1)["items"]]
    await _block(session_factory)

    items = _lane(await _build(session_factory), 1)["items"]

    assert before == [short, long_]                                         # no block: queue order
    assert [(i["job_id"], i["start"], i["end"]) for i in items] == [
        (long_, _t("07:00"), _t("10:00")), (short, _t("10:00"), _t("10:30"))]


async def test_outside_the_block_and_without_a_long_job_waiting_the_queue_order_holds(session_factory):
    a, b, c = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]},
                                                    {"position": 3.0, "printers": [1]}])
    await _edit(session_factory, Job, a, estimate_seconds=3 * 3600, estimate_status="done")          # long: 07:00-10:00, block over by then
    await _edit(session_factory, Job, b, estimate_seconds=1800, estimate_status="done")
    await _edit(session_factory, Job, c, estimate_seconds=4 * 3600, estimate_status="done")
    await _block(session_factory, "06:00", "09:00")

    items = _lane(await _build(session_factory), 1)["items"]

    assert [i["job_id"] for i in items] == [a, b, c]                         # b starts at 10:00, outside the block


async def test_a_long_job_that_cannot_use_the_printer_does_not_jump_the_short_one(session_factory):
    short, long_ = await seed(session_factory, {1: {}, 2: {}}, [{"position": 1.0, "printers": [1]},
                                                                 {"position": 2.0, "printers": [2]}])
    await _edit(session_factory, Job, short, estimate_seconds=1800, estimate_status="done")
    await _edit(session_factory, Job, long_, estimate_seconds=3 * 3600, estimate_status="done")
    await _block(session_factory)

    out = await _build(session_factory)

    assert [i["job_id"] for i in _lane(out, 1)["items"]] == [short]
    assert [i["job_id"] for i in _lane(out, 2)["items"]] == [long_]


async def test_a_blocked_long_job_does_not_jump_the_short_one(session_factory):
    short, long_ = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}])
    await _edit(session_factory, Job, short, estimate_seconds=1800, estimate_status="done")
    await _edit(session_factory, Job, long_, estimate_seconds=3 * 3600, estimate_status="done", status="blocked")
    await _block(session_factory)

    items = _lane(await _build(session_factory), 1)["items"]

    assert [i["job_id"] for i in items] == [short, long_]                   # the claim moves up queued jobs only


async def test_the_block_is_read_on_the_themis_timezone(session_factory):
    from app.models import QueueConfig
    short, long_ = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}])
    await _edit(session_factory, Job, short, estimate_seconds=1800, estimate_status="done")
    await _edit(session_factory, Job, long_, estimate_seconds=3 * 3600, estimate_status="done")
    async with session_factory() as s:
        cfg = await s.get(QueueConfig, 1)
        if cfg is None:
            s.add(QueueConfig(id=1, timezone="Asia/Kathmandu"))
        else:
            cfg.timezone = "Asia/Kathmandu"
        await s.commit()
    await _block(session_factory, "12:00", "18:00")                          # 07:00 UTC is 12:45 in Kathmandu (UTC+5:45)

    items = _lane(await _build(session_factory), 1)["items"]

    assert [i["job_id"] for i in items] == [long_, short]


def _outside(**over):
    return lambda pid: {"state": "RUNNING", "remaining_time": 90, "progress": 40.0, "current_print": "benchy.gcode", **over}


async def test_a_print_started_outside_themis_holds_its_lane_for_the_reported_time(session_factory):
    (q,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    await _edit(session_factory, Job, q, estimate_seconds=600)
    outside, queued = _lane(await _build(session_factory, _outside()), 1)["items"]
    assert outside == {"job_id": None, "name": "benchy.gcode", "status": "printing", "start": _t("07:00"), "end": _t("08:30"),
                       "estimated": False, "draggable": False, "planned": False}
    assert (queued["job_id"], queued["start"]) == (q, _t("08:30"))


async def test_an_outside_print_shows_while_paused_and_with_the_queue_off(session_factory):
    await seed(session_factory, {1: {}}, [])
    await _edit(session_factory, Printer, 1, queue_on=False)
    (item,) = _lane(await _build(session_factory, _outside(state="PAUSE", current_print=None)), 1)["items"]
    assert (item["status"], item["name"], item["end"]) == ("paused", "Print outside the queue", _t("08:30"))


async def test_an_outside_print_without_a_time_is_a_placeholder_unless_it_is_nearly_done(session_factory):
    await seed(session_factory, {1: {}}, [])
    (early,) = _lane(await _build(session_factory, _outside(remaining_time=0, progress=0.0)), 1)["items"]
    (late,) = _lane(await _build(session_factory, _outside(remaining_time=0, progress=99.0)), 1)["items"]
    assert (early["end"], early["estimated"]) == (_t("08:00"), True)
    assert (late["end"], late["estimated"]) == (_t("07:01"), False)


async def test_a_printer_that_is_not_printing_shows_no_outside_print(session_factory):
    await seed(session_factory, {1: {}}, [])
    for state in ("IDLE", "FINISH", "FAILED", "unknown"):      # a finished print's file name and time can linger
        assert _lane(await _build(session_factory, _outside(state=state)), 1)["items"] == []


async def test_a_themis_print_is_not_shown_twice(session_factory):
    (p,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    for status in ("uploading", "printing", "paused"):
        await _edit(session_factory, Job, p, status=status, assigned_printer_id=1, queue_position=None)
        assert [i["job_id"] for i in _lane(await _build(session_factory, _outside()), 1)["items"]] == [p]


async def test_a_job_slicing_behind_an_outside_print_starts_after_it_with_its_own_length(session_factory):
    (j,) = await seed(session_factory, {1: {}}, [{"position": 1.0, "printers": [1]}])
    await _edit(session_factory, Job, j, status="slicing", assigned_printer_id=1, queue_position=None, estimate_seconds=600)
    items = _lane(await _build(session_factory, _outside()), 1)["items"]
    assert [(i["job_id"], i["start"], i["end"]) for i in items] == [(None, _t("07:00"), _t("08:30")), (j, _t("08:30"), _t("08:40"))]
