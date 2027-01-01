"""Setting an AMS slot's filament on a Bambu printer (BIZ-453), over a real socket to a virtual P1S."""
import asyncio
from types import SimpleNamespace

import pytest

from app.plugins.bambu import client as bambu
from app.plugins.bambu import slot_filament
from app.plugins.bambu.client import BambuMQTTClient
from app.services.abstract_printer_client import SlotFilament, SlotFilamentError
from tests.virtual_printers.fake_bambu_mqtt import VirtualBambuBroker, ams_report, install
from tests.waiting import wait_until

CFG = {"ip_address": "127.0.0.1", "serial_number": "01P00A000000000", "access_code": "12345678"}
BLUE_PLA = SlotFilament("PLA", "standard", "#27B2D0")


@pytest.fixture
async def printer(monkeypatch):
    broker = VirtualBambuBroker(report=ams_report())
    install(monkeypatch, broker)
    client = BambuMQTTClient(**CFG)
    client.connect()

    async def reload(**over):
        """The printer reports something else."""
        broker.report = ams_report(**over)
        await asyncio.to_thread(client.refresh_topology, {})

    def commands(name):
        return [m["print"] for m in broker.sessions[0] if (m.get("print") or {}).get("command") == name]

    try:
        await wait_until(lambda: client.connected and client._topology_report.get("ams"), what="the first report")
        yield SimpleNamespace(client=client, broker=broker, reload=reload, commands=commands,
                              set=lambda position, filament: asyncio.to_thread(client.set_slot_filament, position, filament))
    finally:
        await asyncio.to_thread(client.disconnect)
        broker.close()


def _tray(printer, i):
    return printer.broker.report["ams"]["ams"][0]["tray"][i]


async def test_the_slot_is_set_and_the_printer_then_reports_it(printer):
    others = [dict(_tray(printer, i)) for i in (1, 2, 3)]
    await printer.set("0", BLUE_PLA)
    (sent,) = printer.commands("ams_filament_setting")
    assert {k: sent[k] for k in ("ams_id", "slot_id", "tray_id", "tray_info_idx", "tray_type", "tray_color", "nozzle_temp_min", "nozzle_temp_max")} == {
        "ams_id": 0, "slot_id": 0, "tray_id": 0, "tray_info_idx": "GFL99", "tray_type": "PLA", "tray_color": "27B2D0FF",
        "nozzle_temp_min": 190, "nozzle_temp_max": 240}
    topology = await asyncio.to_thread(printer.client.refresh_topology, {})
    assert (topology.positions[0].filament["type"], topology.positions[0].filament["color"]) == ("PLA", "#27B2D0")
    assert [_tray(printer, i) for i in (1, 2, 3)] == others


async def test_a_new_spool_nobody_has_described_can_be_set(printer):
    await printer.set("1", SlotFilament("PETG", None, "#111111"))
    assert (_tray(printer, 1)["tray_type"], _tray(printer, 1)["tray_info_idx"]) == ("PETG", "GFG99")


async def test_the_external_spool_has_its_own_address(printer):
    await printer.set("254", BLUE_PLA)
    (sent,) = printer.commands("ams_filament_setting")
    assert (sent["ams_id"], sent["slot_id"], sent["tray_id"]) == (255, 0, 254)
    assert printer.broker.report["vt_tray"]["tray_color"] == "27B2D0FF"


@pytest.mark.parametrize(("position", "filament", "reason"), [
    ("2", BLUE_PLA, "no spool in this AMS slot"),
    ("3", BLUE_PLA, "reads this spool's tag"),
    ("4", BLUE_PLA, "does not report this AMS slot"),
    ("T0", BLUE_PLA, "does not report this AMS slot"),
    ("0", SlotFilament("PETG", "gf", "#000000"), "no generic profile for PETG-GF"),
    ("0", SlotFilament("Wood", None, "#000000"), "no generic profile for Wood"),
    ("0", SlotFilament("PLA", None, None), "no colour code"),
])
async def test_what_the_ams_can_not_take_is_refused_before_anything_is_sent(printer, position, filament, reason):
    with pytest.raises(SlotFilamentError, match=reason):
        await printer.set(position, filament)
    assert printer.commands("ams_filament_setting") == []


@pytest.mark.parametrize(("state", "reason"), [("RUNNING", "is printing"), ("PAUSE", "is printing"), ("PREPARE", "is busy"), ("SLICING", "is busy")])
async def test_a_printer_with_a_print_on_it_is_left_alone(printer, state, reason):
    await printer.reload(gcode_state=state)
    with pytest.raises(SlotFilamentError, match=reason):
        await printer.set("0", BLUE_PLA)
    assert printer.commands("ams_filament_setting") == []


async def test_an_offline_printer_is_an_error():
    with pytest.raises(SlotFilamentError, match="offline"):
        await asyncio.to_thread(BambuMQTTClient(**CFG).set_slot_filament, "0", BLUE_PLA)


async def test_a_refusal_carries_the_printers_reason(printer):
    printer.broker.slot_writes = "refuse"
    with pytest.raises(SlotFilamentError, match="refused the change: not allowed"):
        await printer.set("0", BLUE_PLA)


async def test_no_answer_is_not_a_success_and_a_late_one_is_not_taken_for_the_next_write(printer, monkeypatch):
    monkeypatch.setattr(bambu, "SLOT_REPLY_TIMEOUT_S", 0.2)
    printer.broker.slot_writes = "ignore"
    with pytest.raises(SlotFilamentError, match="did not confirm"):
        await printer.set("0", BLUE_PLA)
    (first,) = printer.commands("ams_filament_setting")
    monkeypatch.setattr(bambu, "SLOT_REPLY_TIMEOUT_S", 1)
    second = asyncio.create_task(printer.set("0", BLUE_PLA))
    await wait_until(lambda: len(printer.commands("ams_filament_setting")) == 2, what="the second write")
    printer.client._handle_message({"print": {**first, "result": "success"}})
    with pytest.raises(SlotFilamentError, match="did not confirm"):
        await second


async def test_a_slot_with_a_flow_calibration_goes_back_to_the_default_one(printer):
    await printer.set("0", BLUE_PLA)
    assert printer.commands("extrusion_cali_sel") == []                 # nothing to reset
    _tray(printer, 0)["cali_idx"] = 7
    await asyncio.to_thread(printer.client.refresh_topology, {})
    await printer.set("0", BLUE_PLA)
    await wait_until(lambda: printer.commands("extrusion_cali_sel"), what="the calibration reset")
    (reset,) = printer.commands("extrusion_cali_sel")
    assert (reset["cali_idx"], reset["tray_id"], reset["filament_id"], reset["nozzle_diameter"]) == (-1, 0, "GFL99", "0.4")


# --- the message ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("filament", "code", "tray_type"), [
    (SlotFilament("pla", "Silk", "#fff"), "GFL96", "PLA"),
    (SlotFilament("PLA", "plus", "#fff"), "GFL99", "PLA"),               # the AMS has no PLA+
    (SlotFilament("PLA", "cf", "#fff"), "GFL98", "PLA-CF"),
    (SlotFilament("TPU", "95a", "#fff"), "GFU99", "TPU"),
])
def test_a_spool_becomes_the_nearest_generic_material(filament, code, tray_type):
    sent = slot_filament.message(5, filament, "s")
    assert (sent["tray_info_idx"], sent["tray_type"], sent["ams_id"], sent["slot_id"]) == (code, tray_type, 1, 1)


@pytest.mark.parametrize(("temp", "expected"), [(None, (190, 240)), (215, (190, 240)), (250, (190, 250)), (180, (180, 240))])
def test_the_nozzle_range_holds_the_spools_own_temperature(temp, expected):
    sent = slot_filament.message(0, SlotFilament("PLA", None, "#fff", temp), "s")
    assert (sent["nozzle_temp_min"], sent["nozzle_temp_max"]) == expected


@pytest.mark.parametrize(("color", "expected"), [("#27b2d0", "27B2D0FF"), ("#fff", "FFFFFFFF"), ("#FF0000,#D4AF37", "FF0000FF"),
                                                 ("#FF0000>#0000FF", "FF0000FF")])
def test_the_ams_gets_one_opaque_color(color, expected):
    assert slot_filament.tray_color(color) == expected


# --- what the AMS really says about the variant -------------------------------------------------------------------------------

@pytest.mark.parametrize(("tray", "subtype", "known"), [
    ({"tray_type": "PLA", "tray_info_idx": "P79aa486"}, "standard", False),
    ({"tray_type": "PLA", "tray_sub_brands": "PLA Silk"}, "silk", True),
    ({"tray_type": "PLA", "tray_sub_brands": "PLA Basic"}, "standard", True),
    ({"tray_type": "PLA-CF"}, "cf", True),
    ({"tray_type": "PLA", "tray_info_idx": "GFL96"}, "silk", True),
    ({"tray_type": "PLA", "tray_info_idx": "GFL99"}, "standard", False),
    ({"tray_type": "PETG", "tray_uuid": "A1B2C3D4" * 4}, "standard", True),
])
def test_the_variant_is_only_claimed_when_the_printer_said_it(tray, subtype, known):
    (slot,) = BambuMQTTClient._parse_ams({"ams": {"ams": [{"id": "0", "tray": [{"id": "0", **tray}]}]}})
    assert slot["subtype"] == subtype
    assert ("named_subtypes" not in slot) is known


@pytest.mark.parametrize(("base", "named"), [("PLA", ["cf", "gf", "silk"]), ("PETG", ["cf", "gf", "hf"]), ("Wood", ["cf", "gf"])])
def test_a_plain_report_still_rules_out_the_variants_the_ams_can_name(base, named):
    (slot,) = BambuMQTTClient._parse_ams({"ams": {"ams": [{"id": "0", "tray": [{"id": "0", "tray_type": base}]}]}})
    assert slot["named_subtypes"] == named
