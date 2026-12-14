"""BIZ-414 over HTTP: the hold settings, the hold on Fleet, one-click resume, and plate-cleared ending an external-use hold."""
from unittest.mock import MagicMock

import pytest

from app.models import Printer
from app.services.printer_manager import printer_manager
from app.services.queue_engine import QueueEngine


@pytest.fixture
def queue_engine(monkeypatch, session_factory):
    engine = QueueEngine(session_factory, printer_manager, MagicMock())
    monkeypatch.setattr("app.api.routes.printers.queue_engine", engine)
    yield engine
    engine._executor.shutdown(wait=False)


async def _hold(session_factory, printer_id, kind, reason, gate=False):
    async with session_factory() as s:
        p = await s.get(Printer, printer_id)
        p.hold_kind, p.hold_reason, p.hold_at = kind, reason, "t"
        p.awaiting_plate_clear = gate
        await s.commit()


async def _row(client, printer_id):
    return next(p for p in (await client.get("/api/v1/fleet")).json() if p["id"] == printer_id)


async def test_hold_settings_round_trip(client):
    r = await client.get("/api/v1/settings/queue")
    assert (r.json()["hold_alarm_severity"], r.json()["hold_on_print_halt"], r.json()["hold_offline_minutes"],
            r.json()["hold_on_external_use"]) == (None, False, 0, True)
    r = await client.put("/api/v1/settings/queue", json={"hold_alarm_severity": "error", "hold_on_print_halt": True,
                                                         "hold_offline_minutes": 15, "hold_on_external_use": False})
    assert r.status_code == 200, r.text
    body = (await client.get("/api/v1/settings/queue")).json()
    assert (body["hold_alarm_severity"], body["hold_on_print_halt"], body["hold_offline_minutes"],
            body["hold_on_external_use"]) == ("error", True, 15, False)
    await client.put("/api/v1/settings/queue", json={"hold_alarm_severity": "off"})
    assert (await client.get("/api/v1/settings/queue")).json()["hold_alarm_severity"] is None
    assert (await client.put("/api/v1/settings/queue", json={"hold_alarm_severity": "loud"})).status_code == 422


async def test_fleet_shows_the_hold_and_resume_ends_it(client, session_factory, create_printer, queue_engine):
    printer_id = await create_printer()
    await _hold(session_factory, printer_id, "alarm", "Error: Nozzle clog")
    row = await _row(client, printer_id)
    assert (row["hold_kind"], row["holds"]) == ("alarm", ["Error: Nozzle clog"])

    r = await client.post(f"/api/v1/printers/{printer_id}/resume-hold")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert queue_engine._event.is_set()
    row = await _row(client, printer_id)
    assert (row["hold_kind"], row["holds"]) == (None, [])
    assert (await client.post("/api/v1/printers/999/resume-hold")).status_code == 404


@pytest.mark.parametrize("kind, ended", [("external", True), ("alarm", False)])
async def test_plate_cleared_ends_only_an_external_use_hold(client, session_factory, create_printer, queue_engine, kind, ended):
    printer_id = await create_printer()
    await _hold(session_factory, printer_id, kind, "x", gate=True)
    idle = MagicMock(connected=True, is_idle=True)
    printer_manager.register_client(printer_id, idle)
    printer_manager.set_awaiting_plate_clear(printer_id, True)
    assert (await client.post(f"/api/v1/printers/{printer_id}/plate-cleared")).status_code == 200
    async with session_factory() as s:
        p = await s.get(Printer, printer_id)
        assert p.awaiting_plate_clear is False
        assert (p.hold_kind is None) is ended
