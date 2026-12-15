import pytest
import pytest_asyncio
from unittest.mock import MagicMock, patch
from app.services.printer_manager import printer_manager


@pytest_asyncio.fixture
async def printer_id(create_printer) -> int:
    """An Elegoo printer registered with the manager (the conftest stub never connects it)."""
    return await create_printer(name="Test Printer", printer_type="elegoo_centauri",
                                connection_config={"ip_address": "192.168.1.99"})


def _mock_connected_client():
    mock = MagicMock()
    mock.connected = True
    mock.pause_print.return_value = True
    mock.resume_print.return_value = True
    mock.stop_print.return_value = True
    mock.set_chamber_light.return_value = True
    mock.jog_z.return_value = True
    mock.set_fan_speeds.return_value = True
    mock.set_bed_temp.return_value = True
    return mock


# ── Pause ────────────────────────────────────────────────────────────────────

async def test_pause_404_on_missing_printer(client):
    resp = await client.post("/api/v1/printers/999/pause")
    assert resp.status_code == 404


async def test_pause_503_when_not_connected(client, printer_id):
    resp = await client.post(f"/api/v1/printers/{printer_id}/pause")
    assert resp.status_code == 503


async def test_pause_ok(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/pause")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    mock.pause_print.assert_called_once()


# ── Resume ───────────────────────────────────────────────────────────────────

async def test_resume_404_on_missing_printer(client):
    resp = await client.post("/api/v1/printers/999/resume")
    assert resp.status_code == 404


async def test_resume_503_when_not_connected(client, printer_id):
    resp = await client.post(f"/api/v1/printers/{printer_id}/resume")
    assert resp.status_code == 503


async def test_resume_ok(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/resume")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    mock.resume_print.assert_called_once()


# ── Stop ─────────────────────────────────────────────────────────────────────

async def test_stop_404_on_missing_printer(client):
    resp = await client.post("/api/v1/printers/999/stop")
    assert resp.status_code == 404


async def test_stop_503_when_not_connected(client, printer_id):
    resp = await client.post(f"/api/v1/printers/{printer_id}/stop")
    assert resp.status_code == 503


async def test_stop_ok(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/stop")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    mock.stop_print.assert_called_once()


async def test_stop_reconciles_running_job(client, session_factory, printer_id):
    """Stopping a printer that's running a job marks that job cancelled."""
    from datetime import datetime, timezone
    from app.models import Job, UploadedFile

    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock

    # Seed an uploaded file + a printing job assigned to this printer.
    async with session_factory() as session:
        now = datetime.now(timezone.utc).isoformat()
        uf = UploadedFile(original_filename="m.3mf", stored_path="/x/m.3mf", plates=[], uploaded_at=now)
        session.add(uf)
        await session.flush()
        job = Job(uploaded_file_id=uf.id, plate_number=1, status="printing",
                  assigned_printer_id=printer_id, queue_position=1.0, created_at=now, updated_at=now)
        session.add(job)
        await session.commit()
        job_id = job.id

    resp = await client.post(f"/api/v1/printers/{printer_id}/stop")
    assert resp.status_code == 200
    mock.stop_print.assert_called_once()
    updated = await client.get(f"/api/v1/jobs/{job_id}")
    body = updated.json()
    assert body["status"] == "cancelled"
    assert body["assigned_printer_id"] is None


# ── Light ────────────────────────────────────────────────────────────────────

async def test_light_ok_on(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/light", json={"on": True})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    mock.set_chamber_light.assert_called_once_with(True)


async def test_light_ok_off(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/light", json={"on": False})
    assert resp.status_code == 200
    mock.set_chamber_light.assert_called_once_with(False)


async def test_light_404_on_missing_printer(client):
    resp = await client.post("/api/v1/printers/999/light", json={"on": True})
    assert resp.status_code == 404


async def test_light_503_when_not_connected(client, printer_id):
    resp = await client.post(f"/api/v1/printers/{printer_id}/light", json={"on": True})
    assert resp.status_code == 503


# ── Jog-Z ────────────────────────────────────────────────────────────────────

async def test_jog_z_ok(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/jog-z", json={"distance_mm": 10.0})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    mock.jog_z.assert_called_once_with(10.0)


async def test_jog_z_negative(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/jog-z", json={"distance_mm": -10.0})
    assert resp.status_code == 200
    mock.jog_z.assert_called_once_with(-10.0)


async def test_jog_z_404_on_missing_printer(client):
    resp = await client.post("/api/v1/printers/999/jog-z", json={"distance_mm": 5.0})
    assert resp.status_code == 404


async def test_jog_z_503_when_not_connected(client, printer_id):
    resp = await client.post(f"/api/v1/printers/{printer_id}/jog-z", json={"distance_mm": 5.0})
    assert resp.status_code == 503


# ── Fan ──────────────────────────────────────────────────────────────────────

async def test_fan_ok_changes_model_fan_preserves_others(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    with patch.object(printer_manager, "get_normalized_state", return_value={
        "fan_model": 50, "fan_aux": 60, "fan_box": 40,
    }):
        resp = await client.post(
            f"/api/v1/printers/{printer_id}/fan",
            json={"fan": "model", "speed_pct": 100},
        )
    assert resp.status_code == 200
    mock.set_fan_speeds.assert_called_once_with(100, 60, 40)


async def test_fan_ok_changes_aux_fan(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    with patch.object(printer_manager, "get_normalized_state", return_value={
        "fan_model": 80, "fan_aux": 60, "fan_box": 40,
    }):
        resp = await client.post(
            f"/api/v1/printers/{printer_id}/fan",
            json={"fan": "auxiliary", "speed_pct": 0},
        )
    assert resp.status_code == 200
    mock.set_fan_speeds.assert_called_once_with(80, 0, 40)


async def test_fan_ok_changes_box_fan(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    with patch.object(printer_manager, "get_normalized_state", return_value={
        "fan_model": 80, "fan_aux": 60, "fan_box": 40,
    }):
        resp = await client.post(
            f"/api/v1/printers/{printer_id}/fan",
            json={"fan": "box", "speed_pct": 100},
        )
    assert resp.status_code == 200
    mock.set_fan_speeds.assert_called_once_with(80, 60, 100)


async def test_fan_422_on_invalid_fan_name(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    with patch.object(printer_manager, "get_normalized_state", return_value={
        "fan_model": 0, "fan_aux": 0, "fan_box": 0,
    }):
        resp = await client.post(
            f"/api/v1/printers/{printer_id}/fan",
            json={"fan": "turbo", "speed_pct": 100},
        )
    assert resp.status_code == 422
    mock.set_fan_speeds.assert_not_called()  # nothing was sent to the printer


async def test_fan_404_on_missing_printer(client):
    resp = await client.post("/api/v1/printers/999/fan", json={"fan": "model", "speed_pct": 50})
    assert resp.status_code == 404


async def test_fan_503_when_not_connected(client, printer_id):
    resp = await client.post(f"/api/v1/printers/{printer_id}/fan", json={"fan": "model", "speed_pct": 50})
    assert resp.status_code == 503


# ── Bed temp ─────────────────────────────────────────────────────────────────

async def test_bed_temp_ok(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/bed-temp", json={"celsius": 95})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    mock.set_bed_temp.assert_called_once_with(95)


async def test_bed_temp_zero_turns_off(client, printer_id):
    mock = _mock_connected_client()
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/bed-temp", json={"celsius": 0})
    assert resp.status_code == 200
    mock.set_bed_temp.assert_called_once_with(0)


async def test_bed_temp_404_on_missing_printer(client):
    resp = await client.post("/api/v1/printers/999/bed-temp", json={"celsius": 95})
    assert resp.status_code == 404


async def test_bed_temp_503_when_not_connected(client, printer_id):
    resp = await client.post(f"/api/v1/printers/{printer_id}/bed-temp", json={"celsius": 95})
    assert resp.status_code == 503


# ── Console: jog / home / setpoints / direct upload (BIZ-164) ────────────────

from app.services.abstract_printer_client import PrinterCapabilities


def _console_client(**caps):
    mock = _mock_connected_client()
    mock.is_printing = False
    mock.is_idle = True
    mock.get_capabilities.return_value = PrinterCapabilities(**caps)
    for m in ("jog", "jog_z", "home", "home_axes", "set_nozzle_temp", "set_chamber_temp", "upload_file", "start_print"):
        getattr(mock, m).return_value = True
    return mock


async def test_jog_z_needs_no_capability_but_xy_does(client, printer_id):
    mock = _console_client()
    printer_manager._clients[printer_id] = mock

    assert (await client.post(f"/api/v1/printers/{printer_id}/jog", json={"axis": "Z", "distance_mm": -1})).status_code == 200
    mock.jog_z.assert_called_once_with(-1)               # Z goes through jog_z so vendors with a native command (Elegoo) work
    mock.jog.assert_not_called()

    resp = await client.post(f"/api/v1/printers/{printer_id}/jog", json={"axis": "X", "distance_mm": 10})
    assert resp.status_code == 409 and "X/Y jog" in resp.json()["detail"]
    mock.jog.assert_not_called()                                        # the refused move never reached the printer


async def test_xy_jog_with_the_capability_reaches_the_client(client, printer_id):
    mock = _console_client(axis_jog=True)
    printer_manager._clients[printer_id] = mock

    resp = await client.post(f"/api/v1/printers/{printer_id}/jog", json={"axis": "Y", "distance_mm": 5.5})

    assert resp.status_code == 200
    mock.jog.assert_called_once_with("Y", 5.5)
    mock.jog_z.assert_not_called()


@pytest.mark.parametrize("body", [
    {"axis": "E", "distance_mm": 1}, {"axis": "X", "distance_mm": 500}, {"axis": "X", "distance_mm": "far"}, {"axis": "X"},
])
async def test_jog_validation(client, printer_id, body):
    printer_manager._clients[printer_id] = _console_client(axis_jog=True)
    assert (await client.post(f"/api/v1/printers/{printer_id}/jog", json=body)).status_code == 422


async def test_motion_commands_are_refused_while_printing(client, printer_id):
    mock = _console_client(axis_jog=True, home_axes=True)
    mock.is_printing = True
    printer_manager._clients[printer_id] = mock

    assert (await client.post(f"/api/v1/printers/{printer_id}/jog", json={"axis": "Z", "distance_mm": 1})).status_code == 409
    assert (await client.post(f"/api/v1/printers/{printer_id}/home", json={})).status_code == 409
    mock.jog_z.assert_not_called()
    mock.home.assert_not_called()


async def test_motion_and_nozzle_need_a_positively_idle_printer_not_just_a_not_printing_one(client, printer_id):
    """Bambu's PREPARE (heating/levelling) is neither printing nor idle."""
    mock = _console_client(axis_jog=True, nozzle_temp=True)
    mock.is_printing = False
    mock.is_idle = False
    printer_manager._clients[printer_id] = mock

    assert (await client.post(f"/api/v1/printers/{printer_id}/jog", json={"axis": "X", "distance_mm": 1})).status_code == 409
    assert (await client.post(f"/api/v1/printers/{printer_id}/home", json={})).status_code == 409
    assert (await client.post(f"/api/v1/printers/{printer_id}/nozzle-temp", json={"celsius": 0})).status_code == 409
    mock.jog.assert_not_called()
    mock.home.assert_not_called()
    mock.set_nozzle_temp.assert_not_called()


async def test_home_all_always_and_single_axis_only_with_the_capability(client, printer_id):
    mock = _console_client()
    printer_manager._clients[printer_id] = mock
    assert (await client.post(f"/api/v1/printers/{printer_id}/home", json={})).status_code == 200
    mock.home.assert_called_once()

    assert (await client.post(f"/api/v1/printers/{printer_id}/home", json={"axes": "X"})).status_code == 409
    mock.home_axes.assert_not_called()

    mock.get_capabilities.return_value = PrinterCapabilities(home_axes=True)
    assert (await client.post(f"/api/v1/printers/{printer_id}/home", json={"axes": "X"})).status_code == 200
    mock.home_axes.assert_called_once_with("X")
    assert (await client.post(f"/api/v1/printers/{printer_id}/home", json={"axes": "Q"})).status_code == 422


@pytest.mark.parametrize("path,cap,method", [
    ("nozzle-temp", "nozzle_temp", "set_nozzle_temp"),
    ("chamber-temp", "chamber_temp", "set_chamber_temp"),
])
async def test_setpoints_are_capability_gated_and_range_checked(client, printer_id, path, cap, method):
    mock = _console_client()
    printer_manager._clients[printer_id] = mock
    url = f"/api/v1/printers/{printer_id}/{path}"

    assert (await client.post(url, json={"celsius": 60})).status_code == 409
    getattr(mock, method).assert_not_called()

    mock.get_capabilities.return_value = PrinterCapabilities(**{cap: True})
    assert (await client.post(url, json={"celsius": 60})).status_code == 200
    getattr(mock, method).assert_called_once_with(60)
    assert (await client.post(url, json={"celsius": 1000})).status_code == 422
    assert (await client.post(url, json={"celsius": -1})).status_code == 422


async def test_a_printer_that_rejects_the_command_is_a_502_not_a_silent_ok(client, printer_id):
    mock = _console_client(nozzle_temp=True)
    mock.set_nozzle_temp.return_value = False
    printer_manager._clients[printer_id] = mock
    assert (await client.post(f"/api/v1/printers/{printer_id}/nozzle-temp", json={"celsius": 200})).status_code == 502


@pytest.mark.parametrize("path,body", [
    ("jog", {"axis": "Z", "distance_mm": 1}), ("home", {}), ("nozzle-temp", {"celsius": 1}),
])
async def test_console_commands_404_and_503(client, printer_id, path, body):
    assert (await client.post(f"/api/v1/printers/999/{path}", json=body)).status_code == 404
    assert (await client.post(f"/api/v1/printers/{printer_id}/{path}", json=body)).status_code == 503


def _upload(client, printer_id, name="part.gcode", data=b"G28\n", start=None):
    form = {"start": "true"} if start else {}
    return client.post(f"/api/v1/printers/{printer_id}/upload", files={"file": (name, data)}, data=form)


async def test_upload_only_sends_the_file_and_starts_nothing(client, printer_id):
    mock = _console_client(direct_upload=True)
    printer_manager._clients[printer_id] = mock

    resp = await _upload(client, printer_id)

    assert resp.status_code == 200 and resp.json() == {"ok": True, "filename": "part.gcode", "started": False}
    mock.upload_file.assert_called_once_with(b"G28\n", "part.gcode")
    mock.start_print.assert_not_called()


async def test_upload_and_print_starts_the_print_and_marks_the_plate_not_ready(client, printer_id):
    mock = _console_client(direct_upload=True)
    printer_manager._clients[printer_id] = mock

    resp = await _upload(client, printer_id, name="C:\\tmp\\Benchy.gcode.3mf", start=True)

    assert resp.json()["filename"] == "Benchy.gcode.3mf"                    # client path stripped
    mock.start_print.assert_called_once()
    assert mock.start_print.call_args.args[0] == "Benchy.gcode.3mf"
    assert (await client.get(f"/api/v1/printers/{printer_id}")).json()["awaiting_plate_clear"] is True
    assert printer_manager.is_awaiting_plate_clear(printer_id)


async def test_upload_and_print_refuses_a_busy_printer_without_uploading(client, printer_id, session_factory):
    from app.models import Job, UploadedFile
    mock = _console_client(direct_upload=True)
    printer_manager._clients[printer_id] = mock

    mock.is_idle = False
    assert (await _upload(client, printer_id, start=True)).status_code == 409

    mock.is_idle = True
    async with session_factory() as s:                                         # a queue job holds the printer
        f = UploadedFile(original_filename="a.3mf", stored_path="/x", plates=[], uploaded_at="t")
        s.add(f)
        await s.flush()
        s.add(Job(uploaded_file_id=f.id, plate_number=1, status="slicing", assigned_printer_id=printer_id,
                  queue_position=1.0, created_at="t", updated_at="t"))
        await s.commit()
    resp = await _upload(client, printer_id, start=True)
    assert resp.status_code == 409 and "queued job" in resp.json()["detail"]
    mock.upload_file.assert_not_called()
    assert (await _upload(client, printer_id)).status_code == 200              # plain upload is still fine


@pytest.mark.parametrize("name", ["notes.txt", "evil.exe", "", "noext"])
async def test_upload_rejects_other_file_types(client, printer_id, name):
    mock = _console_client(direct_upload=True)
    printer_manager._clients[printer_id] = mock
    assert (await _upload(client, printer_id, name=name or "x")).status_code in (422,)
    mock.upload_file.assert_not_called()


async def test_upload_failure_modes(client, printer_id):
    mock = _console_client(direct_upload=True)
    printer_manager._clients[printer_id] = mock
    mock.upload_file.return_value = False
    assert (await _upload(client, printer_id)).status_code == 502
    mock.upload_file.return_value = True
    mock.start_print.return_value = False
    resp = await _upload(client, printer_id, start=True)
    assert resp.status_code == 502 and "would not start" in resp.json()["detail"]
    assert (await client.get(f"/api/v1/printers/{printer_id}")).json()["awaiting_plate_clear"] is True


async def test_upload_needs_the_capability(client, printer_id):
    mock = _console_client()
    printer_manager._clients[printer_id] = mock
    assert (await _upload(client, printer_id)).status_code == 409


def test_default_client_commands_are_plain_gcode():
    from app.plugins.mock.client import MockPrinterClient
    c = MockPrinterClient.__new__(MockPrinterClient)
    sent: list[str] = []
    c.send_gcode = lambda g: sent.append(g) or True          # type: ignore[method-assign]
    c.jog("x", -2.5)
    c.home_axes("xy")
    c.set_nozzle_temp(210)
    assert sent == ["G91", "G1 X-2.5", "G90", "G28 X Y", "M104 S210"]


async def test_upload_and_print_reserves_the_plate_after_upload_and_before_start(client, printer_id):
    mock = _console_client(direct_upload=True)
    seen: dict = {}

    def upload(data, name):
        seen["gate_during_upload"] = printer_manager.is_awaiting_plate_clear(printer_id)
        return True
    def start(name, options):
        seen["gate_during_start"] = printer_manager.is_awaiting_plate_clear(printer_id)
        return True
    mock.upload_file.side_effect = upload
    mock.start_print.side_effect = start
    printer_manager._clients[printer_id] = mock

    assert (await _upload(client, printer_id, start=True)).status_code == 200
    assert seen == {"gate_during_upload": False, "gate_during_start": True}


async def test_upload_and_print_refuses_an_uncleared_plate_but_upload_only_is_fine(client, printer_id):
    mock = _console_client(direct_upload=True)
    printer_manager._clients[printer_id] = mock
    printer_manager.set_awaiting_plate_clear(printer_id, True)

    resp = await _upload(client, printer_id, start=True)

    assert resp.status_code == 409 and "plate" in resp.json()["detail"]
    mock.upload_file.assert_not_called()
    mock.start_print.assert_not_called()
    assert (await _upload(client, printer_id)).status_code == 200


async def test_a_failed_upload_releases_the_plate_gate_it_took(client, printer_id):
    mock = _console_client(direct_upload=True)
    mock.upload_file.return_value = False
    printer_manager._clients[printer_id] = mock

    assert (await _upload(client, printer_id, start=True)).status_code == 502
    assert not printer_manager.is_awaiting_plate_clear(printer_id)
    assert (await client.get(f"/api/v1/printers/{printer_id}")).json()["awaiting_plate_clear"] is False


async def test_upload_rejects_a_traversal_name_by_extension_and_keeps_only_the_basename(client, printer_id):
    mock = _console_client(direct_upload=True)
    printer_manager._clients[printer_id] = mock
    assert (await _upload(client, printer_id, name="../../etc/passwd")).status_code == 422
    resp = await _upload(client, printer_id, name="../../up/evil.gcode")
    assert resp.json()["filename"] == "evil.gcode"
    mock.upload_file.assert_called_once_with(b"G28\n", "evil.gcode")


async def test_upload_over_the_size_cap_is_413(client, printer_id):
    mock = _console_client(direct_upload=True)
    printer_manager._clients[printer_id] = mock
    with patch("app.api.routes.printers._MAX_DIRECT_UPLOAD_BYTES", 10):
        resp = await _upload(client, printer_id, data=b"x" * 11)
    assert resp.status_code == 413
    mock.upload_file.assert_not_called()


def test_vendor_capability_sets_match_what_each_client_can_actually_do():
    from app.plugins.bambu.client import BambuMQTTClient
    from app.plugins.elegoo_centauri.client import ElegooCentauriClient
    from app.plugins.snapmaker.client import SnapmakerExtendedClient as SnapmakerClient

    def caps(cls):
        return cls.__new__(cls).get_capabilities()

    for cls in (BambuMQTTClient, SnapmakerClient):          # G-code vendors
        c = caps(cls)
        assert (c.axis_jog, c.home_axes, c.nozzle_temp, c.direct_upload) == (True, True, True, True)
        assert c.chamber_temp is False                       # not verifiable → not offered
    e = caps(ElegooCentauriClient)                           # SDCP: only what is known to work
    assert (e.axis_jog, e.home_axes, e.nozzle_temp, e.chamber_temp, e.direct_upload) == (False, False, False, False, True)


def test_relative_jog_always_restores_absolute_mode_and_stops_if_it_cannot_enter_relative():
    from app.plugins.mock.client import MockPrinterClient
    c = MockPrinterClient.__new__(MockPrinterClient)
    sent: list[str] = []
    c.send_gcode = lambda g: sent.append(g) or (g != "G1 X1")     # type: ignore[method-assign]
    assert c.jog("X", 1) is False
    assert sent == ["G91", "G1 X1", "G90"]                        # the move failed, absolute mode is still restored

    sent.clear()
    c.send_gcode = lambda g: sent.append(g) or (g != "G91")       # type: ignore[method-assign]
    assert c.jog("X", 1) is False
    assert sent == ["G91"]                                        # no move was attempted


# ── Refused commands (BIZ-427) ───────────────────────────────────────────────

_CONTROLS = [
    ("pause", None, "pause_print"), ("resume", None, "resume_print"), ("stop", None, "stop_print"),
    ("light", {"on": True}, "set_chamber_light"), ("jog-z", {"distance_mm": 1.0}, "jog_z"),
    ("fan", {"fan": "model", "speed_pct": 50}, "set_fan_speeds"), ("bed-temp", {"celsius": 60}, "set_bed_temp"),
]


@pytest.mark.parametrize("path,body,method", _CONTROLS)
async def test_a_command_the_printer_refuses_is_a_502_not_ok(client, printer_id, path, body, method):
    from app.services.abstract_printer_client import PrinterCapabilities
    mock = _mock_connected_client()
    mock.get_capabilities.return_value = PrinterCapabilities(chamber_light=True, fan_control=True)
    getattr(mock, method).return_value = False
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/{path}", json=body)
    assert (resp.status_code, resp.json()["detail"]) == (502, "Printer rejected the command")


@pytest.mark.parametrize("path,body,method", _CONTROLS)
async def test_a_refusal_with_a_reason_is_a_502_carrying_it(client, printer_id, path, body, method):
    from app.services.abstract_printer_client import CommandRejected
    from app.services.abstract_printer_client import PrinterCapabilities
    mock = _mock_connected_client()
    mock.get_capabilities.return_value = PrinterCapabilities(chamber_light=True, fan_control=True)
    getattr(mock, method).side_effect = CommandRejected("The printer refused the pause command (code 1)")
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/{path}", json=body)
    assert (resp.status_code, resp.json()["detail"]) == (502, "The printer refused the pause command (code 1)")


async def test_a_refused_stop_leaves_the_running_job_alone(client, session_factory, printer_id):
    from datetime import datetime, timezone
    from app.models import Job, UploadedFile
    from app.services.abstract_printer_client import CommandRejected
    mock = _mock_connected_client()
    mock.stop_print.side_effect = CommandRejected("The printer refused the stop command (code 1)")
    printer_manager._clients[printer_id] = mock
    async with session_factory() as session:
        now = datetime.now(timezone.utc).isoformat()
        uf = UploadedFile(original_filename="m.3mf", stored_path="/x/m.3mf", plates=[], uploaded_at=now)
        session.add(uf)
        await session.flush()
        job = Job(uploaded_file_id=uf.id, plate_number=1, status="printing",
                  assigned_printer_id=printer_id, queue_position=1.0, created_at=now, updated_at=now)
        session.add(job)
        await session.commit()
        job_id = job.id

    resp = await client.post(f"/api/v1/printers/{printer_id}/stop")

    assert resp.status_code == 502
    body = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert (body["status"], body["assigned_printer_id"]) == ("printing", printer_id)


@pytest.mark.parametrize("path,body,cap", [("light", {"on": True}, "chamber_light"),
                                           ("fan", {"fan": "box", "speed_pct": 10}, "fan_control")])
async def test_light_and_fan_need_their_capability(client, printer_id, path, body, cap):
    from app.services.abstract_printer_client import PrinterCapabilities
    mock = _mock_connected_client()
    mock.get_capabilities.return_value = PrinterCapabilities()
    printer_manager._clients[printer_id] = mock
    resp = await client.post(f"/api/v1/printers/{printer_id}/{path}", json=body)
    assert resp.status_code == 409
    mock.set_chamber_light.assert_not_called()
    mock.set_fan_speeds.assert_not_called()


async def test_the_real_elegoo_client_reports_a_refused_pause_through_the_api(client, printer_id, monkeypatch):
    from tests.virtual_printers import fake_sdcp
    printer = fake_sdcp.VirtualSdcp()
    printer_manager._clients[printer_id] = fake_sdcp.install(monkeypatch, printer)
    resp = await client.post(f"/api/v1/printers/{printer_id}/pause")         # idle: the printer refuses
    assert (resp.status_code, resp.json()["detail"]) == (502, "The printer refused the pause command (code 1)")


# ── Multi-tool console (BIZ-438) ───────────────────────────────────────────────

async def test_a_nozzle_setpoint_for_one_tool_needs_a_multi_tool_printer(client, printer_id):
    mock = _console_client(nozzle_temp=True)
    mock.set_nozzle_temp.return_value = True
    printer_manager._clients[printer_id] = mock
    assert (await client.post(f"/api/v1/printers/{printer_id}/nozzle-temp", json={"celsius": 210})).status_code == 200
    mock.set_nozzle_temp.assert_called_once_with(210)                     # no tool: the old call, for every plugin

    assert (await client.post(f"/api/v1/printers/{printer_id}/nozzle-temp", json={"celsius": 210, "tool": 2})).status_code == 409
    mock.get_capabilities.return_value = PrinterCapabilities(nozzle_temp=True, multi_nozzle=True)
    assert (await client.post(f"/api/v1/printers/{printer_id}/nozzle-temp", json={"celsius": 215, "tool": 2})).status_code == 200
    mock.set_nozzle_temp.assert_called_with(215, 2)
    assert (await client.post(f"/api/v1/printers/{printer_id}/nozzle-temp", json={"celsius": 215, "tool": -1})).status_code == 422


async def test_tool_select_needs_the_capability_and_an_idle_printer(client, printer_id):
    mock = _console_client()
    mock.select_tool.return_value = True
    printer_manager._clients[printer_id] = mock
    assert (await client.post(f"/api/v1/printers/{printer_id}/tool", json={"tool": 1})).status_code == 409
    mock.select_tool.assert_not_called()

    mock.get_capabilities.return_value = PrinterCapabilities(tool_select=True)
    resp = await client.post(f"/api/v1/printers/{printer_id}/tool", json={"tool": 1})
    assert resp.status_code == 200 and resp.json() == {"ok": True}
    mock.select_tool.assert_called_once_with(1)

    mock.select_tool.return_value = False
    assert (await client.post(f"/api/v1/printers/{printer_id}/tool", json={"tool": 1})).status_code == 502
    mock.is_printing, mock.is_idle = True, False
    assert (await client.post(f"/api/v1/printers/{printer_id}/tool", json={"tool": 0})).status_code == 409
