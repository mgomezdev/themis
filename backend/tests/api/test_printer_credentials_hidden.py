"""The printers API never returns a saved credential (third-party review, Jan 2027): `secrets_set` names them, an edit that leaves one
out keeps it, "" clears it, and a connection test can use the saved ones."""
import json

import pytest

from app.models import Printer
from tests.api_clients import _client_with

CODE, KEY = "s3cr3t-code", "moonraker-key"


async def _saved(session_factory, printer_id: int) -> dict:
    async with session_factory() as s:
        return dict((await s.get(Printer, printer_id)).connection_config)


@pytest.fixture
async def bambu(create_printer) -> int:
    return await create_printer(connection_config={"ip_address": "192.0.2.50", "serial_number": "01P", "access_code": CODE})


async def test_no_answer_of_the_printers_api_holds_a_credential(client, bambu, session_factory):
    created = await client.post("/api/v1/printers", json={
        "name": "B2", "printer_type": "bambu", "connection_config": {"ip_address": "192.0.2.51", "serial_number": "02P", "access_code": CODE}})
    patched = await client.patch(f"/api/v1/printers/{bambu}", json={"name": "Renamed"})
    answers = [created, patched, await client.get("/api/v1/printers"), await client.get(f"/api/v1/printers/{bambu}")]
    assert [r.status_code for r in answers] == [201, 200, 200, 200]
    assert all(CODE not in r.text for r in answers)
    one = answers[-1].json()
    assert one["secrets_set"] == ["access_code"]
    assert one["connection_config"] == {"ip_address": "192.0.2.50", "serial_number": "01P"}
    assert (await _saved(session_factory, bambu))["access_code"] == CODE


async def test_an_edit_keeps_an_omitted_credential_replaces_a_given_one_and_clears_an_empty_one(client, bambu, session_factory):
    shown = (await client.get(f"/api/v1/printers/{bambu}")).json()["connection_config"]
    r = await client.patch(f"/api/v1/printers/{bambu}", json={"connection_config": {**shown, "ip_address": "192.0.2.60"}})
    assert r.status_code == 200, r.text
    assert await _saved(session_factory, bambu) == {"ip_address": "192.0.2.60", "serial_number": "01P", "access_code": CODE}

    await client.patch(f"/api/v1/printers/{bambu}", json={"connection_config": {**shown, "access_code": "new"}})
    assert (await _saved(session_factory, bambu))["access_code"] == "new"

    r = await client.patch(f"/api/v1/printers/{bambu}", json={"connection_config": {**shown, "access_code": ""}})
    assert "access_code" not in await _saved(session_factory, bambu) and r.json()["secrets_set"] == []


async def test_a_printer_of_a_removed_plugin_shows_only_settings_known_to_be_harmless(client, bambu, session_factory):
    async with session_factory() as s:
        row = await s.get(Printer, bambu)
        row.plugin_id, row.printer_type = "gone_vendor", "gone_type"
        row.connection_config = {"ip_address": "192.0.2.50", "some_token": KEY}
        await s.commit()
    one = (await client.get(f"/api/v1/printers/{bambu}")).json()
    assert KEY not in json.dumps(one) and one["secrets_set"] == ["some_token"]
    assert one["connection_config"] == {"ip_address": "192.0.2.50"}


@pytest.fixture
def tested(monkeypatch) -> list[dict]:
    from app.services import printer_setup
    seen: list[dict] = []

    async def fake(printer_type, config):
        seen.append(config)
        return printer_setup.TestOutcome(True, None, True)
    monkeypatch.setattr(printer_setup, "test_unsaved", fake)
    return seen


async def test_a_connection_test_of_a_saved_printer_uses_its_saved_credentials(client, bambu, tested):
    body = {"printer_type": "bambu", "connection_config": {"ip_address": "192.0.2.70", "serial_number": "01P"}, "printer_id": bambu}
    assert (await client.post("/api/v1/printers/test-connection", json=body)).json() == {"ok": True}
    assert tested == [{"ip_address": "192.0.2.70", "serial_number": "01P", "access_code": CODE}]

    body["connection_config"]["access_code"] = "typed"
    await client.post("/api/v1/printers/test-connection", json=body)
    assert tested[1]["access_code"] == "typed"


async def test_a_read_only_key_cannot_send_the_saved_credentials_to_an_address_it_picks(session_factory, bambu, tested):
    async with await _client_with(session_factory, ["printers:read"]) as reader:
        body = {"printer_type": "bambu", "connection_config": {"ip_address": "203.0.113.9"}}
        r = await reader.post("/api/v1/printers/test-connection", json={**body, "printer_id": bambu})
        assert r.status_code == 403 and tested == []
        assert (await reader.post("/api/v1/printers/test-connection", json=body)).status_code == 200
    assert tested == [{"ip_address": "203.0.113.9"}]
