"""BIZ-412 over HTTP: the budget settings, per-printer watts and circuit, a direct start refused with no heating slot free, and
a waiting job's reason on the queue."""
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.models import Job, UploadedFile
from app.services import power_budget
from app.services.abstract_printer_client import PrinterCapabilities
from app.services.printer_manager import printer_manager


async def test_budget_settings_round_trip(client):
    body = (await client.get("/api/v1/settings/queue")).json()
    assert (body["max_heating_printers"], body["max_heating_watts"], body["heating_timeout_minutes"]) == (0, 0, 15)
    r = await client.put("/api/v1/settings/queue", json={"max_heating_printers": 2, "max_heating_watts": 1800,
                                                         "heating_timeout_minutes": 10})
    assert r.status_code == 200, r.text
    body = (await client.get("/api/v1/settings/queue")).json()
    assert (body["max_heating_printers"], body["max_heating_watts"], body["heating_timeout_minutes"]) == (2, 1800, 10)
    assert (await client.put("/api/v1/settings/queue", json={"heating_timeout_minutes": 0})).status_code == 422
    assert (await client.put("/api/v1/settings/queue", json={"max_heating_printers": -1})).status_code == 422


async def test_printer_watts_and_circuit_round_trip(client, create_printer):
    pid = await create_printer()
    r = await client.patch(f"/api/v1/printers/{pid}", json={"heat_watts": 900, "power_circuit": "  garage "})
    assert r.status_code == 200, r.text
    body = (await client.get(f"/api/v1/printers/{pid}")).json()
    assert (body["heat_watts"], body["power_circuit"]) == (900, "garage")
    await client.patch(f"/api/v1/printers/{pid}", json={"heat_watts": None, "power_circuit": ""})
    body = (await client.get(f"/api/v1/printers/{pid}")).json()
    assert (body["heat_watts"], body["power_circuit"]) == (None, None)


def _mock():
    c = MagicMock(connected=True, is_idle=True, is_printing=False)
    c.get_capabilities.return_value = PrinterCapabilities(file_browser=True)
    c.start_print.return_value = True
    return c


async def test_a_direct_start_is_refused_while_the_circuit_is_full(client, create_printer):
    busy = await create_printer(name="A")
    pid = await create_printer(name="B")
    await client.put("/api/v1/settings/queue", json={"max_heating_printers": 1})
    assert power_budget.try_reserve(busy, {busy: SimpleNamespace(power_circuit=None, heat_watts=None)},
                                    power_budget.Budget(max_printers=1))
    printer_manager._clients[pid] = mock = _mock()
    r = await client.post(f"/api/v1/printers/{pid}/files/print", json={"file_id": "b.gcode"})
    assert r.status_code == 409 and "Waiting for power slot" in r.json()["detail"]
    mock.start_print.assert_not_called()
    assert not printer_manager.is_awaiting_plate_clear(pid)

    await client.patch(f"/api/v1/printers/{pid}", json={"power_circuit": "garage"})     # its own circuit: room
    r = await client.post(f"/api/v1/printers/{pid}/files/print", json={"file_id": "b.gcode"})
    assert r.status_code == 200, r.text
    assert power_budget.heating_ids() == sorted([busy, pid])


async def test_a_failed_direct_start_gives_the_slot_back(client, create_printer):
    pid = await create_printer()
    await client.put("/api/v1/settings/queue", json={"max_heating_printers": 1})
    printer_manager._clients[pid] = mock = _mock()
    mock.start_print.return_value = False
    r = await client.post(f"/api/v1/printers/{pid}/files/print", json={"file_id": "b.gcode"})
    assert r.status_code == 502
    assert power_budget.heating_ids() == []


async def test_the_queue_shows_a_job_waiting_for_power(client, session_factory, create_printer):
    await create_printer()
    async with session_factory() as s:
        f = UploadedFile(original_filename="a.3mf", stored_path="/x/a.3mf", plates=[], uploaded_at="t")
        s.add(f)
        await s.flush()
        j = Job(uploaded_file_id=f.id, plate_number=1, queue_position=1.0, status="sliced", created_at="t", updated_at="t")
        s.add(j)
        await s.commit()
        job_id = j.id
    row = next(r for r in (await client.get("/api/v1/queue")).json() if r["id"] == job_id)
    assert row["waiting_reason"] is None
    power_budget.mark_waiting(job_id)
    row = next(r for r in (await client.get("/api/v1/queue")).json() if r["id"] == job_id)
    assert row["waiting_reason"] == "Waiting for power slot"
