"""Fleet backup/restore: credential redaction.

The backup file lands in ~/Downloads and whatever syncs it, so printer LAN
credentials (Bambu access_code, etc.) must not ride along by default.
"""
import pytest

pytestmark = pytest.mark.admin_session        # fleet import is a restore: signed-in admin only


async def _create_bambu_printer(client, access_code="00000000"):
    resp = await client.post(
        "/api/v1/printers",
        json={
            "name": "X1C",
            "printer_type": "bambu",
            "connection_config": {
                "ip_address": "192.168.1.50",
                "access_code": access_code,
                "serial_number": "SN12345",
            },
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_backup_redacts_credentials_by_default(client):
    await _create_bambu_printer(client)
    resp = await client.get("/api/v1/settings/fleet-backup")
    assert resp.status_code == 200
    data = resp.json()
    assert data["credentials_redacted"] is True
    cfg = data["printers"][0]["connection_config"]
    assert cfg["access_code"] == ""
    # Non-secret fields are needed to make the backup useful and must survive.
    assert cfg["ip_address"] == "192.168.1.50"
    assert cfg["serial_number"] == "SN12345"


async def test_backup_never_includes_credentials_even_when_asked(client):
    """A backup never holds a credential in plain text: the old `include_credentials=true` is ignored."""
    await _create_bambu_printer(client, access_code="87654321")
    resp = await client.get("/api/v1/settings/fleet-backup", params={"include_credentials": "true"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["credentials_redacted"] is True
    assert data["printers"][0]["connection_config"]["access_code"] == ""
    assert "87654321" not in resp.text


async def test_import_of_redacted_backup_warns_about_missing_credentials(client):
    original = await _create_bambu_printer(client)
    backup = (await client.get("/api/v1/settings/fleet-backup")).json()

    # Restore into an empty fleet; importing atop the original would duplicate ownership.
    assert (await client.delete(f"/api/v1/printers/{original['id']}")).status_code == 204

    import io
    payload = io.BytesIO(__import__("json").dumps(backup).encode())
    resp = await client.post(
        "/api/v1/settings/fleet-import",
        files={"file": ("backup.json", payload, "application/json")},
    )
    assert resp.status_code == 200, resp.text
    report = resp.json()
    assert report["imported"] == 1
    assert any("access_code" in w and "re-enter" in w for w in report["warnings"])


async def test_backup_carries_the_model_slicer_profile_mappings_and_the_nozzle_variant_and_import_restores_them(client):
    """BIZ-294: with profiles on the model, a restored fleet slices with the same profiles only if the mappings travel with it."""
    import io
    import json
    printer = await _create_bambu_printer(client)
    model = printer["model_uuid"]
    for d, name, default in ((0.4, "P1S 0.4", True), (0.6, "P1S 0.6", False)):
        assert (await client.post(f"/api/v1/printer-models/{model}/slicer-profiles", json={
            "provider_plugin_id": "laminus", "nozzle_diameter_mm": d, "machine_profile": name, "is_default": default})).status_code == 201
    model_url = f"/api/v1/printer-models/{model}"
    assert (await client.patch(model_url, json={"default_slicer_plugin_id": "laminus"})).status_code == 200
    await client.patch(f"/api/v1/printers/{printer['id']}", json={
        "preferred_slicer_plugin_id": "laminus", "nozzle_variant": {"diameter_mm": 0.6, "flow": "standard"},
    })

    backup = (await client.get("/api/v1/settings/fleet-backup")).json()

    assert backup["printers"][0]["nozzle_variant"] == {"diameter_mm": 0.6, "flow": "standard"}
    assert backup["printers"][0]["preferred_slicer_plugin_id"] == "laminus"
    assert backup["model_slicer_defaults"][0]["default_slicer_plugin_id"] == "laminus"
    assert sorted((m["nozzle_diameter_mm"], m["machine_profile"], m["is_default"]) for m in backup["slicer_profiles"]) == [
        (0.4, "P1S 0.4", True), (0.6, "P1S 0.6", False)]
    assert all(m["plugin_id"] == "bambu" and m["model_id"] == "p1s" for m in backup["slicer_profiles"])

    await client.delete(f"/api/v1/printers/{printer['id']}")                                       # wipe, then restore from the file
    await client.patch(model_url, json={"default_slicer_plugin_id": None})
    for m in sorted((await client.get(f"/api/v1/printer-models/{model}/slicer-profiles")).json(), key=lambda m: m["is_default"]):
        assert (await client.delete(f"/api/v1/printer-models/{model}/slicer-profiles/{m['id']}")).status_code == 204   # default last
    assert (await client.get(f"/api/v1/printer-models/{model}/slicer-profiles")).json() == []

    resp = await client.post("/api/v1/settings/fleet-import", files={"file": ("b.json", io.BytesIO(json.dumps(backup).encode()), "application/json")})

    assert resp.status_code == 200 and resp.json()["imported"] == 1, resp.text
    restored = (await client.get(f"/api/v1/printer-models/{model}/slicer-profiles")).json()
    assert sorted((m["nozzle_diameter_mm"], m["machine_profile"], m["is_default"]) for m in restored) == [(0.4, "P1S 0.4", True), (0.6, "P1S 0.6", False)]
    (imported,) = (await client.get("/api/v1/printers")).json()
    assert imported["model_uuid"] == model and imported["nozzle_variant"] == {"diameter_mm": 0.6, "flow": "standard"}
    assert (imported["model_slicer_plugin_id"], imported["preferred_slicer_plugin_id"]) == ("laminus", "laminus")


async def test_import_reads_an_old_backups_current_orca_printer_profile_as_the_raw_override(client):
    import io
    import json
    backup = {"themis_backup_version": 1, "printers": [{
        "name": "Old", "printer_type": "bambu", "connection_config": {}, "orca_printer_profiles": ["Old Machine"],
        "current_orca_printer_profile": "Old Machine", "loaded_filaments": []}]}
    resp = await client.post("/api/v1/settings/fleet-import", files={"file": ("b.json", io.BytesIO(json.dumps(backup).encode()), "application/json")})
    assert resp.status_code == 200 and resp.json()["imported"] == 1
    (p,) = (await client.get("/api/v1/printers")).json()
    assert p["machine_profile_override"] == "Old Machine" and p["model_uuid"]


async def test_backup_restores_topology_configuration_but_reacquires_hardware_facts(client, create_printer, session_factory):
    import io
    import json
    from app.models import Printer
    from app.plugins.mock.client import MockPrinterClient
    from app.services.printer_manager import printer_manager
    pid = await create_printer(printer_type='mock', connection_config={})
    original = MockPrinterClient()
    printer_manager.register_client(pid, original)
    config = {'nozzle_sizes_mm': [.6], 'positions': [{'id': 'S0', 'filament': {'type': 'PLA'}}]}
    r = await client.post(f'/api/v1/printers/{pid}/topology/refresh', json={'configuration': config})
    assert r.status_code == 200, r.text
    backup = (await client.get('/api/v1/settings/fleet-backup')).json()
    assert backup['printers'][0]['topology_config'] == config
    backup['printers'][0].update(topology={'untrusted': True}, topology_revision=999, topology_error='stale')
    assert (await client.delete(f'/api/v1/printers/{pid}')).status_code == 204
    response = await client.post('/api/v1/settings/fleet-import', files={
        'file': ('fleet.json', io.BytesIO(json.dumps(backup).encode()), 'application/json')})
    assert response.status_code == 200 and response.json()['imported'] == 1, response.text
    async with session_factory() as session:
        from sqlalchemy import select
        restored = (await session.execute(select(Printer))).scalar_one()
        restored_id = restored.id
        assert restored.topology_config == config
        assert restored.topology is None and restored.topology_revision == 0 and restored.topology_error is None
    new_client = MockPrinterClient()
    printer_manager.register_client(restored_id, new_client)
    await printer_manager.mark_configured(restored_id)
    async with session_factory() as session:
        restored = await session.get(Printer, restored_id)
        assert restored.topology['tools'][0]['nozzle_mm'] == .6
    assert printer_manager.get_client(restored_id) is new_client


async def test_a_printer_whose_plugin_is_gone_keeps_no_credentials(client, session_factory):
    """Fails closed: with no client to say which fields are secret, only plain address fields survive."""
    from app.models import Printer
    from tests.fake_topology import declared_topology
    async with session_factory() as s:
        s.add(Printer(topology=declared_topology(), name="Ghost", printer_type="gone_plugin", plugin_id="gone_plugin",
                      connection_config={"ip_address": "192.0.2.9", "access_code": "ghost-secret"}))
        await s.commit()
    resp = await client.get("/api/v1/settings/fleet-backup")
    (p,) = [p for p in resp.json()["printers"] if p["name"] == "Ghost"]
    assert p["connection_config"] == {"ip_address": "192.0.2.9", "access_code": ""}
    assert "ghost-secret" not in resp.text


async def test_import_refuses_a_plain_api_key(session_factory):
    """Fleet import is a restore: signed-in admin only (a full-scope plain key is refused)."""
    from httpx import ASGITransport, AsyncClient
    from app.auth import SCOPES
    from app.database import get_session
    from app.main import app
    from app.models import ApiKey
    from app.services.api_key_service import generate_key, hash_key
    raw, prefix = generate_key()
    async with session_factory() as s:
        s.add(ApiKey(name="plain", key_prefix=prefix, key_hash=hash_key(raw), scopes=sorted(SCOPES), enabled=True,
                     created_at="2026-01-01T00:00:00"))
        await s.commit()

    async def session():
        async with session_factory() as s:
            yield s
    app.dependency_overrides[get_session] = session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers={"X-Api-Key": raw}) as c:
            resp = await c.post("/api/v1/settings/fleet-import",
                                files={"file": ("b.json", b'{"themis_backup_version": 1, "printers": []}', "application/json")})
    finally:
        app.dependency_overrides.pop(get_session, None)
    assert resp.status_code == 403


async def test_an_import_too_large_to_be_a_fleet_backup_is_refused_unread(client, monkeypatch):
    from app.api.routes import settings as routes
    monkeypatch.setattr(routes, "_MAX_FLEET_IMPORT_BYTES", 1024)
    for size, status in ((1025, 413), (1024, 400)):                # at the limit it is read, and is no JSON
        r = await client.post("/api/v1/settings/fleet-import", files={"file": ("backup.json", b"x" * size, "application/json")})
        assert r.status_code == status, r.text
