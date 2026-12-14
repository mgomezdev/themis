"""Fleet backup/import carries availability schedules (BIZ-403): the schedule by name, its window, and whether it was paused."""
import pytest
import io
import json

import pytest_asyncio

from app.models import AvailabilitySchedule, Printer
from app.plugins.host import plugin_host
from tests.catalog_helpers import patch_cached_catalog
from sqlalchemy import select

pytestmark = pytest.mark.admin_session        # fleet import is a restore: signed-in admin only


@pytest_asyncio.fixture(autouse=True)
async def _bambu_enabled(session_factory):
    await plugin_host.start()
    await plugin_host.update_config("bambu", enabled=True)


async def _import(client, printers, schedules=None):
    body = {"themis_backup_version": 1, "printers": [{"printer_type": "bambu", **p} for p in printers]}
    if schedules is not None:
        body["schedules"] = schedules
    with patch_cached_catalog({"machine": [], "process": [], "filament": []}):
        resp = await client.post("/api/v1/settings/fleet-import",
                                 files={"file": ("b.json", io.BytesIO(json.dumps(body).encode()), "application/json")})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _by_name(factory, name) -> Printer:
    async with factory() as s:
        return (await s.execute(select(Printer).where(Printer.name == name))).scalar_one()


async def test_the_backup_names_each_printers_schedule_and_carries_the_windows(client, create_printer):
    a = await create_printer(name="A")
    await create_printer(name="B")
    await client.post("/api/v1/schedules", json={"name": "Day", "start_time": "08:00", "end_time": "18:00", "printer_ids": [a]})
    data = (await client.get("/api/v1/settings/fleet-backup")).json()
    assert data["schedules"] == [{"name": "Day", "start_time": "08:00", "end_time": "18:00"}]
    by = {p["name"]: p for p in data["printers"]}
    assert (by["A"]["schedule"], by["A"]["schedule_paused"]) == ("Day", False)
    assert by["B"]["schedule"] is None


async def test_import_recreates_the_schedule_and_attaches_its_printers_keeping_the_queue_state(client, session_factory):
    report = await _import(client, [
        {"name": "Off", "queue_on": False, "queue_paused_reason": "Off schedule: Night", "schedule": "Night"},
        {"name": "Paused", "schedule": "Night", "schedule_paused": True},
        {"name": "Lost", "queue_on": False, "queue_paused_reason": "Off schedule: Gone", "schedule": "Gone"},
    ], [{"name": "Night", "start_time": "20:00", "end_time": "06:00"}, {"name": "", "start_time": "x", "end_time": "y"}])
    async with session_factory() as s:
        (night,) = (await s.execute(select(AvailabilitySchedule))).scalars().all()
    assert (night.name, night.start_time, night.end_time) == ("Night", "20:00", "06:00")
    off = await _by_name(session_factory, "Off")
    assert (off.schedule_id, off.schedule_paused, off.queue_on, off.queue_paused_reason) == (night.id, False, False, "Off schedule: Night")
    assert off.schedule_last_event_at is not None                                   # only later events fire
    assert ((await _by_name(session_factory, "Paused")).schedule_paused) is True
    lost = await _by_name(session_factory, "Lost")
    assert (lost.schedule_id, lost.queue_on, lost.queue_paused_reason) == (None, False, None)   # no stale reason
    assert any("Gone" in w for w in report["warnings"]) and any("Schedule skipped" in w for w in report["warnings"])


async def test_a_name_repeated_in_the_file_is_used_once_and_flagged(client, session_factory):
    report = await _import(client, [{"name": "X", "schedule": "Day "}],
                           [{"name": " Day", "start_time": "08:00", "end_time": "18:00"},
                            {"name": "Day", "start_time": "20:00", "end_time": "06:00"}])
    async with session_factory() as s:
        (day,) = (await s.execute(select(AvailabilitySchedule))).scalars().all()
    assert (day.name, day.start_time, (await _by_name(session_factory, "X")).schedule_id) == ("Day", "08:00", day.id)
    assert any("more than once in the backup" in w for w in report["warnings"])


async def test_an_existing_schedule_of_the_same_name_is_reused(client, create_printer, session_factory):
    await client.post("/api/v1/schedules", json={"name": "Day", "start_time": "07:00", "end_time": "17:00", "printer_ids": []})
    await _import(client, [{"name": "X", "schedule": "Day"}], [{"name": "Day", "start_time": "08:00", "end_time": "18:00"}])
    async with session_factory() as s:
        (day,) = (await s.execute(select(AvailabilitySchedule))).scalars().all()
    assert (day.start_time, (await _by_name(session_factory, "X")).schedule_id) == ("07:00", day.id)
