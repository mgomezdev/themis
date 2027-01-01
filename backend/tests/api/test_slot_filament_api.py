"""Binding a spool to a slot also sets the slot on the printer (BIZ-453): the real routes, services and Bambu client against a
virtual P1S."""
import asyncio
from types import SimpleNamespace

import pytest

from app.models import Printer
from app.plugins.bambu import client as bambu
from app.plugins.bambu.client import BambuMQTTClient
from app.plugins.capabilities.filament_inventory import InvMaterial, InvSpool
from app.services import print_start, slot_filament
from app.services.printer_manager import printer_manager
from tests.fake_providers import FakeInventoryProvider
from tests.inventory_helpers import use_provider
from tests.virtual_printers.fake_bambu_mqtt import VirtualBambuBroker, ams_report, install
from tests.waiting import wait_until


def _spool(ref, color, material="PLA", subtype="standard", temp=None):
    return InvSpool(ref=ref, material_ref="m" + ref, material=InvMaterial(
        ref="m" + ref, name="x", material=material, subtype=subtype, color_hex=color, vendor="Acme", nozzle_temp_c=temp))


@pytest.fixture
async def farm(client, create_printer, monkeypatch):
    broker = VirtualBambuBroker(report=ams_report())
    install(monkeypatch, broker)
    await use_provider(FakeInventoryProvider(spools=[
        _spool("2", "#27B2D0", temp=245), _spool("5", "#FFFFFF"), _spool("20", "#FFFFFF", subtype="plus"),
        _spool("30", "#000000", material="Wood"), _spool("31", "#FFFFFF", subtype="cf"), _spool("32", "#FFFFFF", subtype="gf"),
        _spool("33", "#FFFFFF", subtype="silk")]), plugin_id="spoolman")
    pid = await create_printer(loaded_filaments=[])
    printer = BambuMQTTClient("127.0.0.1", "01P00A000000000", "12345678")
    printer_manager.register_client(pid, printer)
    printer.connect()
    url = f"/api/v1/printers/{pid}"

    async def slots():
        return (await client.get(url)).json()["loaded_filaments"]

    async def bind(index, ref, **typed):
        """What the slot editor sends: the whole list, one slot bound to a spool."""
        sent = await slots()
        sent[index] = {**sent[index], "inventory": {"provider": "spoolman", "spool_ref": ref} if ref else None, **typed}
        resp = await client.patch(url, json={"loaded_filaments": sent})
        assert resp.status_code == 200, resp.text
        return resp.json()

    def writes():
        return [m["print"]["tray_id"] for m in broker.sessions[0] if (m.get("print") or {}).get("command") == "ams_filament_setting"]

    try:
        await wait_until(lambda: printer.connected and printer._topology_report.get("ams"), what="the first report")
        await printer_manager.on_topology_change(pid)
        yield SimpleNamespace(api=client, pid=pid, url=url, broker=broker, printer=printer, slots=slots, bind=bind, writes=writes,
                              conflicts=lambda: client.get(f"{url}/slot-conflicts"))
    finally:
        await asyncio.to_thread(printer.disconnect)
        broker.close()


async def test_binding_a_spool_sets_the_slot_and_the_printers_answer_is_what_is_stored(farm):
    saved = await farm.bind(0, "2")
    assert saved["slot_writes"] == [{"slot": 0, "error": None}]
    tray = farm.broker.report["ams"]["ams"][0]["tray"][0]
    assert (tray["tray_type"], tray["tray_color"], tray["nozzle_temp_max"]) == ("PLA", "27B2D0FF", "245")
    slot = saved["loaded_filaments"][0]
    assert (slot["type"], slot["color"], slot["reported"], slot["inventory"]["spool_ref"]) == ("PLA", "#27B2D0", True, "2")
    assert (await farm.slots()) == saved["loaded_filaments"]
    assert (await farm.conflicts()).json() == {"conflicts": [], "undescribed": [], "writable": True}


async def test_saving_again_sends_nothing_and_neither_does_a_spool_the_slot_already_shows(farm):
    assert (await farm.bind(0, "5"))["slot_writes"] == []                 # the slot already is white PLA
    await farm.bind(1, "2")
    assert farm.writes() == [1]
    assert (await farm.bind(1, "2"))["slot_writes"] == []
    assert (await farm.bind(1, None))["slot_writes"] == []                # unbinding
    assert farm.writes() == [1]


async def test_typed_values_are_never_sent(farm):
    assert (await farm.bind(0, None, type="ABS", color="#123456"))["slot_writes"] == []
    assert farm.writes() == []


async def test_a_pla_plus_spool_does_not_conflict_with_an_ams_that_only_knows_pla(farm):
    assert (await farm.bind(0, "20"))["slot_writes"] == []
    assert (await farm.slots())[0]["named_subtypes"] == ["cf", "gf", "silk"]
    assert (await farm.conflicts()).json()["conflicts"] == []


@pytest.mark.parametrize(("ref", "tray_type", "code"), [("31", "PLA-CF", "GFL98"), ("33", "PLA", "GFL96")])
async def test_a_variant_the_ams_can_name_is_sent_although_type_and_color_already_match(farm, ref, tray_type, code):
    assert (await farm.bind(0, ref))["slot_writes"] == [{"slot": 0, "error": None}]
    tray = farm.broker.report["ams"]["ams"][0]["tray"][0]
    assert (tray["tray_type"], tray["tray_info_idx"]) == (tray_type, code)
    assert (await farm.conflicts()).json()["conflicts"] == []


async def test_a_glass_filled_spool_on_a_plain_slot_conflicts_since_the_ams_can_not_be_told(farm):
    (write,) = (await farm.bind(0, "32"))["slot_writes"]
    assert "PLA-GF" in write["error"]
    assert (await farm.conflicts()).json()["conflicts"] == [0]


async def test_a_new_spools_slot_can_be_sent_again_after_a_failure(farm):
    farm.broker.slot_writes = "refuse"
    assert (await farm.bind(1, "2"))["slot_writes"][0]["error"]
    assert (await farm.conflicts()).json() == {"conflicts": [], "undescribed": [1], "writable": True}
    farm.broker.slot_writes = "accept"
    assert (await farm.api.post(f"{farm.url}/slots/1/set-on-printer")).json() == {"slot": 1, "error": None}
    assert (await farm.conflicts()).json() == {"conflicts": [], "undescribed": [], "writable": True}


async def test_a_row_added_by_hand_is_not_taken_for_one_of_the_printers_slots(farm):
    slots = await farm.slots()
    added = {"slot": 3, "type": "PLA", "color": "#FFFFFF", "inventory": {"provider": "spoolman", "spool_ref": "2"}}
    resp = await farm.api.patch(farm.url, json={"loaded_filaments": [*slots[1:], added]})
    assert resp.status_code == 200 and resp.json()["slot_writes"] == []
    assert farm.writes() == []


async def test_a_printer_that_stops_answering_is_not_asked_for_every_slot(farm, monkeypatch):
    monkeypatch.setattr(bambu, "SLOT_REPLY_TIMEOUT_S", 0.2)
    farm.broker.slot_writes = "ignore"
    slots = await farm.slots()
    for i in (0, 1):
        slots[i] = {**slots[i], "inventory": {"provider": "spoolman", "spool_ref": "2"}}
    writes = (await farm.api.patch(farm.url, json={"loaded_filaments": slots})).json()["slot_writes"]
    assert [(w["slot"], "did not confirm" in w["error"]) for w in writes] == [(0, True), (1, True)]
    assert farm.writes() == [0]


async def test_a_cancelled_write_keeps_the_start_lock_until_the_printer_is_done_with_it(farm, session_factory, monkeypatch):
    monkeypatch.setattr(bambu, "SLOT_REPLY_TIMEOUT_S", 0.5)
    farm.broker.slot_writes = "ignore"
    async with session_factory() as s:
        printer = await s.get(Printer, farm.pid)
    printer.loaded_filaments = [{**printer.loaded_filaments[0], "inventory": {"provider": "spoolman", "spool_ref": "2"}}]
    lock = print_start.lock_for(farm.pid)
    writing = asyncio.create_task(slot_filament.send(printer, [0]))
    await wait_until(farm.writes, what="the write")
    assert lock.locked()
    writing.cancel()
    await asyncio.sleep(0)
    assert lock.locked() and farm.printer._slot_write_lock.locked()
    with pytest.raises(asyncio.CancelledError):
        await writing
    assert not lock.locked() and not farm.printer._slot_write_lock.locked()


async def test_a_client_can_not_claim_what_the_printer_reports(farm):
    await farm.bind(0, "20", named_subtypes=[])
    assert (await farm.slots())[0]["named_subtypes"] == ["cf", "gf", "silk"]


async def test_a_refused_write_keeps_the_binding_says_why_and_can_be_sent_again(farm):
    farm.broker.slot_writes = "refuse"
    saved = await farm.bind(0, "2")
    (write,) = saved["slot_writes"]
    assert write["slot"] == 0 and "not allowed" in write["error"]
    assert saved["loaded_filaments"][0]["inventory"]["spool_ref"] == "2"
    assert (await farm.conflicts()).json() == {"conflicts": [0], "undescribed": [], "writable": True}

    retry = f"{farm.url}/slots/0/set-on-printer"
    again = await farm.api.post(retry)
    assert again.status_code == 200 and "not allowed" in again.json()["error"]
    farm.broker.slot_writes = "accept"
    assert (await farm.api.post(retry)).json() == {"slot": 0, "error": None}
    assert (await farm.slots())[0]["color"] == "#27B2D0"
    assert (await farm.conflicts()).json()["conflicts"] == []


async def test_a_filament_the_ams_can_not_hold_is_reported_on_its_own_slot_only(farm):
    slots = await farm.slots()
    for i, ref in ((0, "30"), (1, "2")):
        slots[i] = {**slots[i], "inventory": {"provider": "spoolman", "spool_ref": ref}}
    first, second = (await farm.api.patch(farm.url, json={"loaded_filaments": slots})).json()["slot_writes"]
    assert first["slot"] == 0 and "Wood" in first["error"]
    assert second == {"slot": 1, "error": None}


async def test_nothing_is_sent_while_themis_starts_a_print_there(farm):
    async with print_start.lock_for(farm.pid):
        (write,) = (await farm.bind(0, "2"))["slot_writes"]
    assert "busy with this printer" in write["error"]
    assert farm.writes() == []


async def test_set_on_printer_needs_a_slot_and_a_bound_spool(farm, create_printer):
    assert (await farm.api.post(f"{farm.url}/slots/9/set-on-printer")).status_code == 404
    assert (await farm.api.post(f"{farm.url}/slots/0/set-on-printer")).status_code == 409           # no spool bound
    assert (await farm.api.post("/api/v1/printers/999/slots/0/set-on-printer")).status_code == 404
    other = await create_printer(loaded_filaments=[{"slot": 0, "type": "PLA", "inventory": {"provider": "spoolman", "spool_ref": "2"}}])
    assert (await farm.api.post(f"/api/v1/printers/{other}/slots/0/set-on-printer")).status_code == 409      # not connected


async def test_set_on_printer_is_a_printer_control(farm, client):
    key = (await client.post("/api/v1/api-keys", json={"name": "k", "scopes": ["printers:read", "printers:write"]})).json()
    resp = await client.post(f"{farm.url}/slots/0/set-on-printer", headers={"X-API-Key": key["key"]})
    assert resp.status_code == 403
    slots = await farm.slots()
    slots[0]["inventory"] = {"provider": "spoolman", "spool_ref": "2"}
    saved = await client.patch(farm.url, json={"loaded_filaments": slots}, headers={"X-API-Key": key["key"]})
    assert saved.status_code == 200 and saved.json()["slot_writes"] == []            # the binding is saved, the printer left alone
    assert saved.json()["loaded_filaments"][0]["inventory"]["spool_ref"] == "2" and farm.writes() == []


async def test_a_printer_that_can_not_be_set_from_themis_keeps_working_as_before(client, create_printer):
    await use_provider(FakeInventoryProvider(spools=[_spool("2", "#27B2D0")]), plugin_id="spoolman")
    pid = await create_printer()
    resp = await client.patch(f"/api/v1/printers/{pid}", json={"loaded_filaments": [
        {"slot": 0, "type": "PLA", "inventory": {"provider": "spoolman", "spool_ref": "2"}}]})
    assert resp.status_code == 200 and resp.json()["slot_writes"] == []
