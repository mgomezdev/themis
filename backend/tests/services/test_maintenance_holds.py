"""BIZ-413: maintenance holds (escalation threshold, snooze, mark-done) and the done history."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from app.models import Job, MaintenanceHistory, MaintenanceItem, MaintenanceTrigger, Printer, PrinterMaintenanceState
from app.services import maintenance_service as ms, printer_holds
from app.services.abstract_printer_client import PrinterCapabilities
from app.services.printer_manager import PrinterManager
from app.services.queue_engine import QueueEngine
from tests.services.test_queue_upload_start import _seed_uploading_job

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _item(can_hold=True, scope="general"):
    return MaintenanceItem(id=1, name="Wash plate", scope=scope, enabled=True, can_hold=can_hold)


def _state(**kw):
    base = dict(printer_id=1, maintenance_item_id=1, last_done_at=NOW.isoformat(), baseline_job_count=0,
                baseline_print_seconds=0, snoozed_until=None)
    base.update(kw)
    return PrinterMaintenanceState(**base)


def _printer(jobs=0, seconds=0):
    return Printer(id=1, name="P1", lifetime_job_count=jobs, lifetime_print_seconds=seconds)


def _trig(kind="job_count", amount=10, unit=None, hold_after=None):
    return MaintenanceTrigger(trigger_type=kind, amount=amount, unit=unit, hold_after=hold_after)


def test_not_due_holds_nothing():
    v = ms.evaluate(_item(), [_trig()], _printer(jobs=9), _state(), NOW)
    assert (v.due, v.overdue, v.escalated, v.held) == (False, None, False, False)


def test_due_without_grace_holds_at_once():
    v = ms.evaluate(_item(), [_trig()], _printer(jobs=10), _state(), NOW)
    assert v.due and v.held and v.overdue == "due now"


def test_warns_before_the_hold_threshold_and_holds_after_it():
    trig = [_trig(hold_after=3)]
    warn = ms.evaluate(_item(), trig, _printer(jobs=12), _state(), NOW)
    assert warn.due and not warn.held and warn.overdue == "2 jobs past due"
    held = ms.evaluate(_item(), trig, _printer(jobs=13), _state(), NOW)
    assert held.held and held.hold_reason("Wash plate") == "Maintenance overdue: Wash plate (3 jobs past due)"


def test_an_item_that_cannot_hold_only_warns():
    v = ms.evaluate(_item(can_hold=False), [_trig()], _printer(jobs=50), _state(), NOW)
    assert v.due and not v.escalated and not v.held


def test_calendar_and_print_hours_use_their_own_units():
    cal = ms.evaluate(_item(), [_trig("calendar", 1, "weeks", hold_after=1)],
                      _printer(), _state(last_done_at=(NOW - timedelta(days=13)).isoformat()), NOW)
    assert cal.due and not cal.held                     # 0.9 weeks past due < 1 week of grace
    cal2 = ms.evaluate(_item(), [_trig("calendar", 1, "weeks", hold_after=1)],
                       _printer(), _state(last_done_at=(NOW - timedelta(days=14)).isoformat()), NOW)
    assert cal2.held
    hours = ms.evaluate(_item(), [_trig("job_time", 100, hold_after=10)], _printer(seconds=105 * 3600), _state(), NOW)
    assert hours.due and not hours.held and hours.overdue == "5 print hours past due"


def test_snooze_lifts_the_hold_until_it_ends():
    trig = [_trig()]
    snoozed = ms.evaluate(_item(), trig, _printer(jobs=20), _state(snoozed_until=(NOW + timedelta(hours=2)).isoformat()), NOW)
    assert snoozed.escalated and not snoozed.held and snoozed.snoozed_until is not None
    over = ms.evaluate(_item(), trig, _printer(jobs=20), _state(snoozed_until=(NOW - timedelta(minutes=1)).isoformat()), NOW)
    assert over.held and over.snoozed_until is None


async def _seed(factory, *, jobs=12, hold_after=None, can_hold=True):
    async with factory() as s:
        s.add(Printer(id=1, name="P1", printer_type="bambu", connection_config={}, lifetime_job_count=jobs))
        item = MaintenanceItem(name="Wash plate", scope="general", can_hold=can_hold, created_at="t", updated_at="t")
        s.add(item)
        await s.flush()
        s.add(MaintenanceTrigger(maintenance_item_id=item.id, trigger_type="job_count", amount=10, hold_after=hold_after))
        await s.commit()
        return item.id


async def test_holds_reads_without_a_state_row_and_mark_done_releases_and_records(session_factory):
    item_id = await _seed(session_factory)
    async with session_factory() as s:
        printer = await s.get(Printer, 1)
        assert await printer_holds.reasons(s, [printer]) == {1: ["Maintenance overdue: Wash plate (2 jobs past due)"]}
        assert (await s.execute(select(PrinterMaintenanceState))).first() is None    # read-only
        await ms.mark_done(s, printer, await s.get(MaintenanceItem, item_id), note="  new PEI sheet ")
    async with session_factory() as s:
        assert await printer_holds.reasons(s, [await s.get(Printer, 1)]) == {}
        rows = (await s.execute(select(MaintenanceHistory))).scalars().all()
        assert [(r.note, r.job_count) for r in rows] == [("new PEI sheet", 12)]


async def test_mark_done_ends_a_snooze(session_factory):
    item_id = await _seed(session_factory, jobs=30)
    async with session_factory() as s:
        printer, item = await s.get(Printer, 1), await s.get(MaintenanceItem, item_id)
        state = await ms.snooze(s, printer, item, hours=4)
        assert state.snoozed_until is not None
        assert await printer_holds.reasons(s, [printer]) == {}
        state = await ms.mark_done(s, printer, item)
        assert state.snoozed_until is None


async def test_a_disabled_item_holds_nothing(session_factory):
    item_id = await _seed(session_factory, jobs=50)
    async with session_factory() as s:
        (await s.get(MaintenanceItem, item_id)).enabled = False
        await s.commit()
        assert await printer_holds.reasons(s, [await s.get(Printer, 1)]) == {}


def _client():
    printer = Mock(connected=True, is_idle=True, file_upload_supported=True)
    printer.serialize_state.side_effect = lambda _: {"state": "IDLE"}
    printer.get_capabilities.return_value = PrinterCapabilities()
    printer.start_print.return_value = True
    return printer


@pytest.mark.parametrize("held", [False, True])
async def test_a_held_printer_starts_no_sliced_job(session_factory, tmp_path, held):
    job_id, _ = await _seed_uploading_job(session_factory, tmp_path, status="sliced")
    async with session_factory() as s:
        row = await s.get(Printer, 1)
        row.configured, row.lifetime_job_count = True, 15 if held else 5
        item = MaintenanceItem(name="Wash plate", scope="general", can_hold=True, created_at="t", updated_at="t")
        s.add(item)
        await s.flush()
        s.add(MaintenanceTrigger(maintenance_item_id=item.id, trigger_type="job_count", amount=10))
        await s.commit()
    manager = PrinterManager()
    manager.set_session_factory(session_factory)
    await manager.load_awaiting_plate_clear_from_db()
    await manager.load_configured_from_db()
    client = _client()
    manager.register_client(1, client)
    engine = QueueEngine(session_factory, manager, Mock(_data_dir=tmp_path))
    try:
        await engine._process_queue()
        await asyncio.gather(*engine._job_tasks)
        assert client.start_print.call_count == (0 if held else 1)
        async with session_factory() as s:
            assert (await s.get(Job, job_id)).status == ("sliced" if held else "printing")
    finally:
        await engine.stop()


@pytest.mark.parametrize("held", [False, True])
async def test_a_held_printer_claims_nothing(session_factory, tmp_path, held):
    from unittest.mock import AsyncMock, patch
    from tests.fake_topology import declared_topology
    async with session_factory() as s:
        s.add(Printer(topology=declared_topology(), id=1, name="P1", printer_type="bambu", connection_config={},
                      configured=True, lifetime_job_count=15 if held else 5))
        item = MaintenanceItem(name="Wash plate", scope="general", can_hold=True, created_at="t", updated_at="t")
        s.add(item)
        await s.flush()
        s.add(MaintenanceTrigger(maintenance_item_id=item.id, trigger_type="job_count", amount=10))
        await s.commit()
    manager = PrinterManager()
    manager.set_session_factory(session_factory)
    await manager.load_configured_from_db()
    manager.register_client(1, _client())
    engine = QueueEngine(session_factory, manager, Mock(_data_dir=tmp_path))
    try:
        with patch.object(engine, "_try_claim_for_printer", AsyncMock()) as claim, \
                patch.object(engine, "_try_resume_sliced_job", AsyncMock(return_value=False)):
            await engine._process_queue_cycle()
        assert claim.await_count == (0 if held else 1)
    finally:
        await engine.stop()
