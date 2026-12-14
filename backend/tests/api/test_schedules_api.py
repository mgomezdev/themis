"""Availability schedules API (BIZ-403)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.models import AvailabilitySchedule, Printer
from app.services import schedules


def _window(inside: bool) -> tuple[str, str]:
    """A window that contains now (UTC, the default Themis timezone), or one that doesn't."""
    now = datetime.now(timezone.utc)
    if inside:
        return (now - timedelta(minutes=30)).strftime("%H:%M"), (now + timedelta(minutes=30)).strftime("%H:%M")
    return (now + timedelta(minutes=60)).strftime("%H:%M"), (now + timedelta(minutes=120)).strftime("%H:%M")


async def _printer(factory, pid) -> Printer:
    async with factory() as s:
        return await s.get(Printer, pid)


async def test_create_assigns_printers_without_touching_their_queue_by_default(client, create_printer, session_factory):
    a, b = await create_printer(), await create_printer()
    start, end = _window(inside=False)
    r = await client.post("/api/v1/schedules", json={"name": "Day", "start_time": start, "end_time": end, "printer_ids": [a, b]})
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["name"], out["printer_ids"], out["available_now"]) == ("Day", [a, b], False)
    assert out["next_event"]["kind"] == "start"
    p = await _printer(session_factory, a)
    assert (p.schedule_id, p.schedule_paused, p.queue_on) == (out["id"], False, True)       # future events only
    assert p.schedule_last_event_at is not None
    assert [s["id"] for s in (await client.get("/api/v1/schedules")).json()] == [out["id"]]


async def test_apply_now_enforces_the_window_immediately(client, create_printer, session_factory):
    pid = await create_printer()
    start, end = _window(inside=False)
    r = await client.post("/api/v1/schedules", json={"name": "Day", "start_time": start, "end_time": end,
                                                     "printer_ids": [pid], "apply_now": True})
    assert r.status_code == 201, r.text
    p = await _printer(session_factory, pid)
    assert (p.queue_on, p.queue_paused_reason) == (False, "Off schedule: Day")
    fleet = next(x for x in (await client.get("/api/v1/fleet")).json() if x["id"] == pid)
    assert (fleet["schedule_id"], fleet["schedule_paused"], fleet["queue_on"]) == (r.json()["id"], False, False)


async def test_a_printer_moves_from_one_schedule_to_another(client, create_printer):
    pid = await create_printer()
    first = (await client.post("/api/v1/schedules", json={"name": "A", "start_time": "08:00", "end_time": "18:00",
                                                          "printer_ids": [pid]})).json()
    second = (await client.post("/api/v1/schedules", json={"name": "B", "start_time": "20:00", "end_time": "06:00",
                                                           "printer_ids": [pid]})).json()
    listed = {s["id"]: s["printer_ids"] for s in (await client.get("/api/v1/schedules")).json()}
    assert listed == {first["id"]: [], second["id"]: [pid]}


async def test_patch_replaces_the_printer_set_and_detaches_the_removed_ones(client, create_printer, session_factory):
    a, b = await create_printer(), await create_printer()
    sid = (await client.post("/api/v1/schedules", json={"name": "Day", "start_time": "08:00", "end_time": "18:00",
                                                        "printer_ids": [a]})).json()["id"]
    async with session_factory() as s:                                    # turned off by its schedule
        p = await s.get(Printer, a)
        p.queue_on, p.queue_paused_reason = False, "Off schedule: Day"
        await s.commit()
    r = await client.patch(f"/api/v1/schedules/{sid}", json={"printer_ids": [b]})
    assert r.status_code == 200 and r.json()["printer_ids"] == [b]
    p = await _printer(session_factory, a)
    assert (p.schedule_id, p.queue_on, p.queue_paused_reason) == (None, False, None)


async def test_retiming_resets_every_printer_and_apply_now_enforces_it(client, create_printer, session_factory):
    pid = await create_printer()
    sid = (await client.post("/api/v1/schedules", json={"name": "Day", "start_time": "08:00", "end_time": "18:00",
                                                        "printer_ids": [pid]})).json()["id"]
    async with session_factory() as s:
        p = await s.get(Printer, pid)
        p.schedule_last_event_at = "2020-01-01T00:00:00+00:00"
        await s.commit()
    start, end = _window(inside=False)
    r = await client.patch(f"/api/v1/schedules/{sid}", json={"start_time": start, "end_time": end, "apply_now": True})
    assert r.status_code == 200, r.text
    p = await _printer(session_factory, pid)
    assert p.schedule_last_event_at > "2026" and (p.queue_on, p.queue_paused_reason) == (False, "Off schedule: Day")


async def test_retiming_leaves_a_paused_schedule_paused(client, create_printer, session_factory):
    pid = await create_printer()
    sid = (await client.post("/api/v1/schedules", json={"name": "Day", "start_time": "08:00", "end_time": "18:00",
                                                        "printer_ids": [pid]})).json()["id"]
    async with session_factory() as s:
        p = await s.get(Printer, pid)
        p.schedule_paused, p.queue_on = True, True
        await s.commit()
    start, end = _window(inside=False)
    r = await client.patch(f"/api/v1/schedules/{sid}", json={"start_time": start, "end_time": end, "apply_now": True})
    assert r.status_code == 200, r.text
    p = await _printer(session_factory, pid)
    assert (p.schedule_paused, p.queue_on, p.queue_paused_reason) == (True, True, None)


async def test_a_rename_alone_leaves_the_printers_alone(client, create_printer, session_factory):
    pid = await create_printer()
    sid = (await client.post("/api/v1/schedules", json={"name": "Day", "start_time": "08:00", "end_time": "18:00",
                                                        "printer_ids": [pid]})).json()["id"]
    async with session_factory() as s:
        p = await s.get(Printer, pid)
        p.schedule_paused, p.schedule_last_event_at = True, "2020-01-01T00:00:00+00:00"
        await s.commit()
    r = await client.patch(f"/api/v1/schedules/{sid}", json={"name": "Days", "apply_now": True})
    assert r.status_code == 200 and r.json()["name"] == "Days"
    p = await _printer(session_factory, pid)
    assert (p.schedule_paused, p.schedule_last_event_at) == (True, "2020-01-01T00:00:00+00:00")


async def test_a_rename_refreshes_the_off_schedule_reason_of_its_printers(client, create_printer, session_factory):
    pid = await create_printer()
    start, end = _window(inside=False)
    sid = (await client.post("/api/v1/schedules", json={"name": "Day", "start_time": start, "end_time": end,
                                                        "printer_ids": [pid], "apply_now": True})).json()["id"]
    assert (await _printer(session_factory, pid)).queue_paused_reason == "Off schedule: Day"
    assert (await client.patch(f"/api/v1/schedules/{sid}", json={"name": "Days"})).status_code == 200
    p = await _printer(session_factory, pid)
    assert (p.queue_on, p.queue_paused_reason) == (False, "Off schedule: Days")


async def test_delete_detaches_its_printers(client, create_printer, session_factory):
    pid = await create_printer()
    sid = (await client.post("/api/v1/schedules", json={"name": "Day", "start_time": "08:00", "end_time": "18:00",
                                                        "printer_ids": [pid]})).json()["id"]
    assert (await client.delete(f"/api/v1/schedules/{sid}")).json() == {"deleted": sid}
    assert (await _printer(session_factory, pid)).schedule_id is None
    async with session_factory() as s:
        assert await s.get(AvailabilitySchedule, sid) is None
    assert (await client.delete(f"/api/v1/schedules/{sid}")).status_code == 404


@pytest.mark.parametrize("body", [
    {"name": "X", "start_time": "08:00", "end_time": "08:00"},             # empty window
    {"name": "X", "start_time": "8:00", "end_time": "18:00"},              # not zero-padded
    {"name": "X", "start_time": "08:00", "end_time": "25:00"},
    {"name": " ", "start_time": "08:00", "end_time": "18:00"},
    {"name": "X", "start_time": "08:00", "end_time": "18:00", "printer_ids": [999]},
])
async def test_create_validation(client, body):
    assert (await client.post("/api/v1/schedules", json=body)).status_code == 422
    assert (await client.get("/api/v1/schedules")).json() == []


async def test_patch_cannot_make_an_empty_window(client):
    sid = (await client.post("/api/v1/schedules", json={"name": "Day", "start_time": "08:00", "end_time": "18:00"})).json()["id"]
    assert (await client.patch(f"/api/v1/schedules/{sid}", json={"end_time": "08:00"})).status_code == 422
    assert (await client.patch(f"/api/v1/schedules/{sid}", json={"name": None})).status_code == 422
    assert (await client.get("/api/v1/schedules")).json()[0]["end_time"] == "18:00"


async def test_switching_the_queue_off_by_hand_pauses_the_schedule_and_resume_hands_it_back(client, create_printer, session_factory):
    pid = await create_printer()
    start, end = _window(inside=True)
    sid = (await client.post("/api/v1/schedules", json={"name": "Day", "start_time": start, "end_time": end,
                                                        "printer_ids": [pid]})).json()["id"]
    await client.patch(f"/api/v1/printers/{pid}", json={"queue_on": False})
    p = await _printer(session_factory, pid)
    assert (p.queue_on, p.schedule_paused) == (False, True)

    await client.patch(f"/api/v1/printers/{pid}", json={"queue_on": True})      # on by hand: still paused until resumed
    assert (await _printer(session_factory, pid)).schedule_paused is True
    await client.patch(f"/api/v1/printers/{pid}", json={"queue_on": False})

    r = await client.post(f"/api/v1/printers/{pid}/schedule/resume", json={"apply_now": True})
    assert r.status_code == 200, r.text
    assert r.json() == {"printer_id": pid, "schedule_id": sid, "queue_on": True, "schedule_paused": False}
    assert (await _printer(session_factory, pid)).queue_on is True


async def test_resume_without_apply_now_waits_for_the_next_event(client, create_printer, session_factory):
    pid = await create_printer()
    await client.post("/api/v1/schedules", json={"name": "Day", "start_time": "08:00", "end_time": "18:00", "printer_ids": [pid]})
    await client.patch(f"/api/v1/printers/{pid}", json={"queue_on": False})
    r = await client.post(f"/api/v1/printers/{pid}/schedule/resume", json={})
    assert r.json()["queue_on"] is False and r.json()["schedule_paused"] is False


async def test_resume_needs_a_schedule(client, create_printer):
    pid = await create_printer()
    assert (await client.post(f"/api/v1/printers/{pid}/schedule/resume", json={})).status_code == 409
    assert (await client.post("/api/v1/printers/999/schedule/resume", json={})).status_code == 404


async def test_the_timezone_setting_is_validated_and_drives_available_now(client):
    assert (await client.put("/api/v1/settings/queue", json={"timezone": "Mars/Olympus"})).status_code == 422
    assert (await client.get("/api/v1/settings/queue")).json()["timezone"] == "UTC"
    start, end = _window(inside=True)                                     # inside in UTC
    await client.post("/api/v1/schedules", json={"name": "Day", "start_time": start, "end_time": end})
    assert (await client.get("/api/v1/schedules")).json()[0]["available_now"] is True
    r = await client.put("/api/v1/settings/queue", json={"timezone": "Asia/Kathmandu"})   # UTC+5:45: an hour off either way
    assert r.status_code == 200 and r.json()["timezone"] == "Asia/Kathmandu"
    assert (await client.get("/api/v1/schedules")).json()[0]["available_now"] is False


async def test_changing_the_timezone_restarts_every_schedule_from_now(client, create_printer, session_factory):
    pid = await create_printer()
    await client.post("/api/v1/schedules", json={"name": "Day", "start_time": "08:00", "end_time": "18:00", "printer_ids": [pid]})
    async with session_factory() as s:
        (await s.get(Printer, pid)).schedule_last_event_at = "2020-01-01T00:00:00+00:00"
        await s.commit()
    before = schedules.utcnow().isoformat()
    await client.put("/api/v1/settings/queue", json={"timezone": "Europe/Berlin"})
    assert (await _printer(session_factory, pid)).schedule_last_event_at >= before
    await client.put("/api/v1/settings/queue", json={"operator_name": "Sam"})            # no zone change: untouched
    stamped = (await _printer(session_factory, pid)).schedule_last_event_at
    await client.put("/api/v1/settings/queue", json={"timezone": "Europe/Berlin"})
    assert (await _printer(session_factory, pid)).schedule_last_event_at == stamped
