from tests.printer_ips import ip_config
import pytest
from unittest.mock import MagicMock


async def test_get_printer_types(client):
    response = await client.get("/api/v1/printers/types")
    assert response.status_code == 200
    types = response.json()
    assert isinstance(types, list)
    plugin_ids = {t["plugin_id"] for t in types}
    assert "bambu" in plugin_ids
    assert "elegoo_centauri" in plugin_ids


async def test_list_printers_empty(client):
    response = await client.get("/api/v1/printers")
    assert response.status_code == 200
    assert response.json() == []


async def test_create_printer(client):
    payload = {
        "name": "X1 Carbon",
        "printer_type": "bambu",
        "connection_config": {"ip_address": "192.168.1.10", "serial_number": "ABC", "access_code": "secret"},
        "orca_printer_profiles": ["Bambu Lab P1S 0.4"],
        "machine_profile_override": "Bambu Lab P1S 0.4",
    }
    response = await client.post("/api/v1/printers", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "X1 Carbon"
    assert data["printer_type"] == "bambu"
    assert data["id"] is not None


async def test_get_printer(client):
    create = await client.post("/api/v1/printers", json={
        "name": "P1S", "printer_type": "bambu",
        "connection_config": {"ip_address": "1.2.3.4", "serial_number": "X", "access_code": "Y"},
        "orca_printer_profiles": [], "machine_profile_override": None,
    })
    printer_id = create.json()["id"]
    response = await client.get(f"/api/v1/printers/{printer_id}")
    assert response.status_code == 200
    assert response.json()["id"] == printer_id


async def test_get_printer_not_found(client):
    response = await client.get("/api/v1/printers/9999")
    assert response.status_code == 404


async def test_update_printer(client):
    create = await client.post("/api/v1/printers", json={
        "name": "Old Name", "printer_type": "bambu",
        "connection_config": ip_config(), "orca_printer_profiles": [], "machine_profile_override": None,
    })
    printer_id = create.json()["id"]
    response = await client.patch(f"/api/v1/printers/{printer_id}", json={"name": "New Name"})
    assert response.status_code == 200
    assert response.json()["name"] == "New Name"


async def test_patch_can_clear_and_omit_current_preset(client):
    create = await client.post("/api/v1/printers", json={
        "name": "P", "printer_type": "bambu", "connection_config": ip_config(),
        "orca_printer_profiles": ["Bambu Lab P1S 0.4"],
        "machine_profile_override": "Bambu Lab P1S 0.4",
    })
    pid = create.json()["id"]
    # Explicit null clears the preset.
    r = await client.patch(f"/api/v1/printers/{pid}", json={"machine_profile_override": None})
    assert r.status_code == 200
    assert r.json()["machine_profile_override"] is None
    # Set it again, then a PATCH that omits the key leaves it unchanged.
    await client.patch(f"/api/v1/printers/{pid}", json={"machine_profile_override": "Bambu Lab P1S 0.4"})
    r = await client.patch(f"/api/v1/printers/{pid}", json={"name": "P2"})
    assert r.json()["machine_profile_override"] == "Bambu Lab P1S 0.4"


async def test_delete_printer(client):
    create = await client.post("/api/v1/printers", json={
        "name": "Temp", "printer_type": "bambu",
        "connection_config": ip_config(), "orca_printer_profiles": [], "machine_profile_override": None,
    })
    printer_id = create.json()["id"]
    response = await client.delete(f"/api/v1/printers/{printer_id}")
    assert response.status_code == 204
    response = await client.get(f"/api/v1/printers/{printer_id}")
    assert response.status_code == 404
    assert printer_id not in [p["id"] for p in (await client.get("/api/v1/printers")).json()]
    assert printer_id not in [p["id"] for p in (await client.get("/api/v1/fleet")).json()]     # gone from the live fleet too


async def test_delete_printer_refuses_with_active_job(client, session_factory, create_job):
    """A printer physically running a job must not be deletable — removing the DB
    row can't stop the machine, and it would strand the job unresolved."""
    from app.models import Job

    create = await client.post("/api/v1/printers", json={
        "name": "Busy", "printer_type": "bambu",
        "connection_config": ip_config(), "orca_printer_profiles": [], "machine_profile_override": None,
    })
    printer_id = create.json()["id"]
    job_id = await create_job(printer_id=printer_id)

    async with session_factory() as session:
        job = await session.get(Job, job_id)
        job.status = "printing"
        job.assigned_printer_id = printer_id
        await session.commit()

    response = await client.delete(f"/api/v1/printers/{printer_id}")
    assert response.status_code == 409

    response = await client.get(f"/api/v1/printers/{printer_id}")
    assert response.status_code == 200
    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()  # the job it was running is undisturbed
    assert (job["status"], job["assigned_printer_id"]) == ("printing", printer_id)


async def test_delete_printer_disconnects_live_client(client):
    """The MQTT/WebSocket client must be torn down, not left reconnecting forever."""
    from app.services.printer_manager import printer_manager

    create = await client.post("/api/v1/printers", json={
        "name": "Live", "printer_type": "bambu",
        "connection_config": ip_config(), "orca_printer_profiles": [], "machine_profile_override": None,
    })
    printer_id = create.json()["id"]

    mock_client = MagicMock()
    printer_manager._clients[printer_id] = mock_client
    try:
        response = await client.delete(f"/api/v1/printers/{printer_id}")
        assert response.status_code == 204
        mock_client.disconnect.assert_called_once()
        assert printer_id not in printer_manager.get_all_printer_ids()
    finally:
        printer_manager._clients.pop(printer_id, None)


async def test_delete_printer_unlinks_gcode_from_disk(client, tmp_path, session_factory, create_job):
    """Deleting a printer's GcodeFile rows must also remove the files they point at."""
    from app.models import GcodeFile

    create = await client.post("/api/v1/printers", json={
        "name": "P", "printer_type": "bambu",
        "connection_config": ip_config(), "orca_printer_profiles": [], "machine_profile_override": None,
    })
    printer_id = create.json()["id"]
    job_id = await create_job(printer_id=printer_id)

    gcode_path = tmp_path / "out.gcode"
    gcode_path.write_text("G28")

    async with session_factory() as session:
        session.add(GcodeFile(job_id=job_id, printer_id=printer_id, path=str(gcode_path)))
        await session.commit()

    response = await client.delete(f"/api/v1/printers/{printer_id}")
    assert response.status_code == 204
    assert not gcode_path.exists()


async def test_delete_printer_blocks_job_left_with_no_config(client, session_factory, create_job):
    """A job whose only config pointed at the deleted printer must become visibly
    'blocked' rather than sitting in the queue unclaimable and invisible."""
    from app.models import Job

    create = await client.post("/api/v1/printers", json={
        "name": "OnlyOne", "printer_type": "bambu",
        "connection_config": ip_config(), "orca_printer_profiles": [], "machine_profile_override": None,
    })
    printer_id = create.json()["id"]
    job_id = await create_job(printer_id=printer_id)

    response = await client.delete(f"/api/v1/printers/{printer_id}")
    assert response.status_code == 204

    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert job.status == "blocked"
        assert job.block_reason


async def test_delete_printer_clears_printed_on_reference_on_its_finished_jobs(client, session_factory, create_job):
    """jobs.printed_on_printer_id has no FK (v025), so deletion must null it or analytics would point at a dead id."""
    from app.models import Job

    printer_id = (await client.post("/api/v1/printers", json={
        "name": "Doomed", "printer_type": "bambu",
        "connection_config": ip_config(), "orca_printer_profiles": [], "machine_profile_override": None,
    })).json()["id"]
    job_id = await create_job(printer_id=printer_id)
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        job.status, job.printed_on_printer_id = "failed", printer_id
        await session.commit()

    assert (await client.delete(f"/api/v1/printers/{printer_id}")).status_code == 204

    async with session_factory() as session:
        assert (await session.get(Job, job_id)).printed_on_printer_id is None




@pytest.mark.asyncio
class _FakeConnClient:
    """Minimal client for exercising the test-connection route logic."""
    def __init__(self, connects, endpoint=None):
        self._connects = connects
        self._endpoint = endpoint
        self.connected = False

    def connect(self, loop=None):
        if self._connects:
            self.connected = True

    def control_endpoint(self):
        return self._endpoint

    def disconnect(self, *a, **k):
        pass


async def test_test_connection_success(client, monkeypatch):
    import app.api.routes.printers as pr
    monkeypatch.setattr(pr.printer_setup, "TEST_CONNECT_POLL_S", 0.5)
    monkeypatch.setattr(pr.printer_setup, "create_client_from_config", lambda *a, **k: _FakeConnClient(connects=True))
    r = await client.post("/api/v1/printers/test-connection",
                          json={"printer_type": "bambu", "connection_config": {}})
    assert r.status_code == 200
    assert r.json() == {"ok": True}


async def test_test_connection_unreachable_gives_hint(client, monkeypatch):
    import app.api.routes.printers as pr
    monkeypatch.setattr(pr.printer_setup, "TEST_CONNECT_POLL_S", 0.3)
    # 127.0.0.1:59999 is closed → the probe classifies it as unreachable.
    monkeypatch.setattr(pr.printer_setup, "create_client_from_config",
                        lambda *a, **k: _FakeConnClient(connects=False, endpoint=("127.0.0.1", 59999)))
    r = await client.post("/api/v1/printers/test-connection",
                          json={"printer_type": "bambu", "connection_config": {}})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert "Couldn't reach" in body["error"]


async def test_test_connection_unknown_type_is_rejected(client):
    resp = await client.post(
        "/api/v1/printers/test-connection",
        json={"printer_type": "not_a_real_type", "connection_config": {}},
    )
    assert resp.status_code == 422


def _bambu(name: str, **extra) -> dict:
    return {
        "name": name,
        "printer_type": "bambu",
        "connection_config": {"ip_address": "192.168.1.10", "access_code": "12345678", "serial_number": name},
        **extra,
    }


async def test_list_printers_reports_disconnected_when_no_live_client(client):
    created = await client.post("/api/v1/printers", json=_bambu("SN001"))
    assert created.status_code == 201

    printers = (await client.get("/api/v1/printers")).json()
    assert [p["id"] for p in printers] == [created.json()["id"]]
    assert printers[0]["connected"] is False


async def test_loaded_filaments_default_to_empty_list(client):
    resp = await client.post("/api/v1/printers", json=_bambu("SN1"))
    assert resp.status_code == 201
    assert resp.json()["loaded_filaments"] == []


async def test_loaded_filaments_round_trip_on_create_including_null_filament_id(client):
    slots = [
        {"slot": 0, "filament_id": None, "name": "Bambu PLA Matte", "type": "PLA", "color": "#ff0000"},
        {"slot": 1, "filament_id": "GFA00", "name": "Generic PLA", "type": "PLA", "color": "#cccccc"},
    ]
    created = await client.post("/api/v1/printers", json=_bambu("SN2", loaded_filaments=slots))
    assert created.status_code == 201
    stored = [{**s, "subtype": "standard", "manufacturer": None} for s in slots]          # every stored slot carries the tuple
    assert created.json()["loaded_filaments"] == stored

    fetched = (await client.get(f"/api/v1/printers/{created.json()['id']}")).json()
    assert fetched["loaded_filaments"] == stored
    assert fetched["loaded_filaments"][0]["filament_id"] is None


async def test_patch_loaded_filaments_replaces_and_persists(client):
    created = await client.post("/api/v1/printers", json=_bambu("SN3"))
    printer_id = created.json()["id"]
    slots = [{"slot": 0, "filament_id": None, "name": "Bambu PETG HF", "type": "PETG", "color": "#00aaff"}]

    resp = await client.patch(f"/api/v1/printers/{printer_id}", json={"loaded_filaments": slots})
    assert resp.status_code == 200
    stored = [{**slots[0], "subtype": "standard", "manufacturer": None}]
    assert resp.json()["loaded_filaments"] == stored
    assert (await client.get(f"/api/v1/printers/{printer_id}")).json()["loaded_filaments"] == stored


async def _printer_for_slicer(client):
    r = await client.post("/api/v1/printers", json={
        "name": "S", "printer_type": "bambu", "connection_config": ip_config(), "orca_printer_profiles": [],
        "machine_profile_override": None})
    return r.json()["id"]


async def test_preferred_slicer_defaults_to_null_and_is_set_cleared_and_kept(client):
    pid = await _printer_for_slicer(client)
    assert (await client.get(f"/api/v1/printers/{pid}")).json()["preferred_slicer_plugin_id"] is None
    r = await client.patch(f"/api/v1/printers/{pid}", json={"preferred_slicer_plugin_id": "laminus"})
    assert r.status_code == 200 and r.json()["preferred_slicer_plugin_id"] == "laminus"
    # Persisted: re-read the row, not just the PATCH response.
    assert (await client.get(f"/api/v1/printers/{pid}")).json()["preferred_slicer_plugin_id"] == "laminus"
    # A PATCH that omits the key leaves it alone; an explicit null (or empty string) clears it.
    r = await client.patch(f"/api/v1/printers/{pid}", json={"name": "S2"})
    assert r.json()["preferred_slicer_plugin_id"] == "laminus"
    r = await client.patch(f"/api/v1/printers/{pid}", json={"preferred_slicer_plugin_id": None})
    assert r.json()["preferred_slicer_plugin_id"] is None
    await client.patch(f"/api/v1/printers/{pid}", json={"preferred_slicer_plugin_id": "laminus"})
    r = await client.patch(f"/api/v1/printers/{pid}", json={"preferred_slicer_plugin_id": ""})
    assert r.json()["preferred_slicer_plugin_id"] is None


async def test_preferred_slicer_must_be_a_gcode_produce_plugin(client):
    pid = await _printer_for_slicer(client)
    for bad in ("nope", "bambu"):                      # unknown id; a plugin that does not provide gcode.produce
        r = await client.patch(f"/api/v1/printers/{pid}", json={"preferred_slicer_plugin_id": bad})
        assert r.status_code == 422 and "gcode.produce" in r.text
    assert (await client.get(f"/api/v1/printers/{pid}")).json()["preferred_slicer_plugin_id"] is None


async def test_the_legacy_current_orca_printer_profile_key_is_still_accepted_as_the_machine_profile_override(client):
    """BIZ-294 renamed the field, but external API clients (the e2e suite, scripts) still send the old key on create and edit."""
    created = await client.post("/api/v1/printers", json={"name": "Old client", "printer_type": "bambu", "connection_config": ip_config(),
                                                          "current_orca_printer_profile": "Bambu Lab P1S 0.4 nozzle"})
    assert created.status_code == 201, created.text
    assert created.json()["machine_profile_override"] == "Bambu Lab P1S 0.4 nozzle"
    assert created.json()["machine_profile"] == "Bambu Lab P1S 0.4 nozzle"

    pid = created.json()["id"]
    patched = await client.patch(f"/api/v1/printers/{pid}", json={"current_orca_printer_profile": "Other"})
    assert patched.json()["machine_profile_override"] == "Other"
    cleared = await client.patch(f"/api/v1/printers/{pid}", json={"current_orca_printer_profile": None})
    assert cleared.json()["machine_profile_override"] is None
    omitted = await client.patch(f"/api/v1/printers/{pid}", json={"name": "Renamed"})
    assert omitted.json()["machine_profile_override"] is None and omitted.json()["name"] == "Renamed"


async def test_editing_a_per_print_option_reaches_the_live_client(client, create_printer, monkeypatch):
    """Per-print options don't reconnect, so the connected client must be told."""
    from app.services.printer_manager import printer_manager
    pid = await create_printer()
    printer = (await client.get(f"/api/v1/printers/{pid}")).json()
    seen: list[dict] = []

    class Live:
        connected = False

        def apply_options(self, config):
            seen.append(config)

    monkeypatch.setitem(printer_manager._clients, pid, Live())
    body = {**printer["connection_config"], "flow_cali": "0"}
    r = await client.patch(f"/api/v1/printers/{pid}", json={"connection_config": body})
    assert r.status_code == 200
    assert seen and seen[-1]["flow_cali"] == "0"
