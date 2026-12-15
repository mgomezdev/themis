"""BIZ-414: holds Themis places itself — a print it didn't send, a severe alarm, a halted print, a long connection loss —
and how each ends (resume, plate-cleared)."""
from __future__ import annotations

from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.models import Job, JobPrinterConfig, Printer, PrinterAlarm, QueueConfig, UploadedFile
from app.services import alarms, printer_holds
from app.services.abstract_printer_client import PrinterCapabilities
from app.services.printer_manager import PrinterManager
from app.services.queue_engine import QueueEngine
from tests.fake_topology import declared_topology


def _client(state="RUNNING", connected=True):
    c = Mock(connected=connected, is_idle=state in ("IDLE", "FINISH"))
    c.serialize_state.side_effect = lambda _: {"state": state}
    c.get_capabilities.return_value = PrinterCapabilities()
    c.get_alarms.return_value = []
    return c


async def _seed(factory, **cfg):
    async with factory() as s:
        s.add(Printer(topology=declared_topology(), id=1, name="P1", printer_type="bambu", connection_config={}, configured=True))
        s.add(QueueConfig(id=1, **cfg))
        await s.commit()


async def _engine(factory, tmp_path, client):
    manager = PrinterManager()
    manager.set_session_factory(factory)
    await manager.load_awaiting_plate_clear_from_db()
    manager.register_client(1, client)
    return QueueEngine(factory, manager, Mock(_data_dir=tmp_path)), manager


async def _printer(factory) -> Printer:
    async with factory() as s:
        return await s.get(Printer, 1)


@pytest.fixture(autouse=True)
def _quiet_notify():
    with patch("app.services.notify.notify", AsyncMock()) as n:
        yield n


async def test_a_print_themis_did_not_send_holds_the_printer_and_gates_the_plate(session_factory, tmp_path, _quiet_notify):
    await _seed(session_factory)
    engine, manager = await _engine(session_factory, tmp_path, _client("RUNNING"))
    try:
        await engine._hold_pass([1])
        p = await _printer(session_factory)
        assert (p.hold_kind, p.hold_reason, p.awaiting_plate_clear) == ("external", "In use outside Themis", True)
        assert manager.is_awaiting_plate_clear(1)
        _quiet_notify.assert_awaited_once()
        async with session_factory() as s:
            assert await printer_holds.reasons(s, [await s.get(Printer, 1)]) == {1: ["In use outside Themis"]}
    finally:
        await engine.stop()


@pytest.mark.parametrize("case", ["themis-job", "plate-gate", "idle", "setting-off"])
async def test_not_external(session_factory, tmp_path, case):
    await _seed(session_factory, hold_on_external_use=case != "setting-off")
    if case == "themis-job":
        async with session_factory() as s:
            f = UploadedFile(original_filename="a.3mf", stored_path="/x", plates=[], uploaded_at="t")
            s.add(f)
            await s.flush()
            j = Job(uploaded_file_id=f.id, plate_number=1, queue_position=1.0, status="printing", assigned_printer_id=1,
                    created_at="t", updated_at="t")
            s.add(j)
            await s.flush()
            s.add(JobPrinterConfig(job_id=j.id, printer_id=1, print_profile=""))
            await s.commit()
    if case == "plate-gate":
        async with session_factory() as s:
            (await s.get(Printer, 1)).awaiting_plate_clear = True
            await s.commit()
    engine, _ = await _engine(session_factory, tmp_path, _client("IDLE" if case == "idle" else "RUNNING"))
    try:
        await engine._hold_pass([1])
        assert (await _printer(session_factory)).hold_kind is None
    finally:
        await engine.stop()


async def test_the_busy_edge_checks_at_once(session_factory, tmp_path):
    await _seed(session_factory)
    client = _client("IDLE")
    engine, manager = await _engine(session_factory, tmp_path, client)
    manager.set_connectivity_callback(engine.on_connectivity)
    try:
        await manager.on_state_change(1, None)
        assert (await _printer(session_factory)).hold_kind is None
        client.is_idle = False
        client.serialize_state.side_effect = lambda _: {"state": "RUNNING"}
        await manager.on_state_change(1, None)
        assert (await _printer(session_factory)).hold_kind == "external"
    finally:
        await engine.stop()


@pytest.mark.parametrize("minutes, offline_for, held", [(0, 9999, False), (10, 300, False), (10, 601, True)])
async def test_a_long_connection_loss_holds(session_factory, tmp_path, minutes, offline_for, held):
    await _seed(session_factory, hold_offline_minutes=minutes)
    client = _client("IDLE", connected=False)
    engine, manager = await _engine(session_factory, tmp_path, client)
    now = [1000.0]
    manager._clock = lambda: now[0]
    manager._offline_since[1] = 1000.0
    now[0] += offline_for
    try:
        await engine._hold_pass([1])
        p = await _printer(session_factory)
        assert (p.hold_kind == "offline") is held
        if held:
            assert p.hold_reason == "Lost connection for 10 min"
            assert not p.awaiting_plate_clear            # only an external print gates the plate
    finally:
        await engine.stop()


def _alarm(sev):
    return PrinterAlarm(printer_id=1, code="E1", severity=sev, message="Nozzle clog", first_seen="t", last_seen="t")


@pytest.mark.parametrize("floor, sev, held", [(None, "fatal", False), ("error", "warning", False), ("error", "error", True),
                                              ("error", "fatal", True)])
async def test_alarm_at_or_above_the_setting_holds(session_factory, floor, sev, held):
    await _seed(session_factory, hold_alarm_severity=floor)
    async with session_factory() as s:
        row = _alarm(sev)
        s.add(row)
        await s.commit()
        assert await alarms.hold_for_alarms(s, await s.get(Printer, 1), [row]) is held
    p = await _printer(session_factory)
    assert (p.hold_kind, p.hold_reason) == (("alarm", f"{sev.capitalize()}: Nozzle clog") if held else (None, None))


async def test_the_first_hold_wins_and_resume_ends_it(session_factory):
    await _seed(session_factory)
    async with session_factory() as s:
        assert await printer_holds.place(s, 1, "alarm", "Error: x")
        assert not await printer_holds.place(s, 1, "external", "In use outside Themis")
        await s.commit()
    assert (await _printer(session_factory)).hold_kind == "alarm"
    async with session_factory() as s:
        assert not await printer_holds.release(s, 1, ("external",))     # a plate clear does not end an alarm hold
        assert await printer_holds.release(s, 1)
        await s.commit()
    assert (await _printer(session_factory)).hold_kind is None


@pytest.mark.parametrize("setting", [False, True])
async def test_a_halted_print_holds_when_set(session_factory, tmp_path, setting):
    await _seed(session_factory, hold_on_print_halt=setting)
    async with session_factory() as s:
        f = UploadedFile(original_filename="a.3mf", stored_path="/x", plates=[], uploaded_at="t")
        s.add(f)
        await s.flush()
        j = Job(uploaded_file_id=f.id, plate_number=1, queue_position=1.0, status="printing", assigned_printer_id=1,
                created_at="t", updated_at="t")
        s.add(j)
        await s.commit()
        job_id = j.id
    engine, _ = await _engine(session_factory, tmp_path, _client("PAUSE"))
    try:
        with patch.object(engine, "_publish_job_event", AsyncMock()), patch.object(engine, "_fire_webhooks", AsyncMock()), \
                patch.object(engine, "_fire_notifications", AsyncMock()):
            assert await engine.note_print_blocked(job_id, 1, origin="bambu", reason="Filament runout")
        p = await _printer(session_factory)
        assert (p.hold_kind, p.hold_reason) == (("halt", "Print halted: Filament runout") if setting else (None, None))
    finally:
        await engine.stop()
