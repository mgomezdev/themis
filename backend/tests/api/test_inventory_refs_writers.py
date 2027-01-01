"""One test per writer of the legacy ids (BIZ-217): every path that stores a spool binding must write the provider-namespaced
form next to the legacy one. Each fails if its writer skips the normalizer."""

from types import SimpleNamespace

import pytest
from sqlalchemy import update

from app.models import Printer
from app.plugins.capabilities.filament_inventory import CAPABILITY, InvMaterial, InvSpool
from app.plugins.host import plugin_host
from app.services import filament_matching as fm, printer_topology
from app.services.abstract_printer_client import PrinterCapabilities
from app.services.printer_manager import printer_manager
from tests.fake_providers import FakeInventoryProvider
from tests.inventory_helpers import use_provider

INV7 = {"provider": "spoolman", "spool_ref": "7"}


async def _slots(client, printer_id):
    return (await client.get(f"/api/v1/printers/{printer_id}")).json()["loaded_filaments"]


# --- printers: create + whole-list PATCH ----------------------------------------------------------------------------------------------

async def test_create_printer_with_the_legacy_key_stores_the_namespaced_binding(client, create_printer):
    pid = await create_printer(loaded_filaments=[{"slot": 0, "type": "PLA", "spoolman_spool_id": "7"}])
    assert await _slots(client, pid) == [
        {"slot": 0, "type": "PLA", "subtype": "standard", "manufacturer": None, "spoolman_spool_id": "7", "inventory": INV7}]


async def test_patch_old_key_only_new_key_only_and_both(client, create_printer):
    pid = await create_printer(loaded_filaments=[{"slot": 0, "type": "PLA"}, {"slot": 1, "type": "PETG"}])

    await client.patch(f"/api/v1/printers/{pid}", json={"loaded_filaments": [
        {"slot": 0, "type": "PLA", "spoolman_spool_id": "7"},                                                # old key only
        {"slot": 1, "type": "PETG", "inventory": {"provider": "spoolman", "spool_ref": "8"}}]})              # new key only
    a, b = await _slots(client, pid)
    assert (a["inventory"], a["spoolman_spool_id"]) == (INV7, "7")
    assert (b["inventory"]["spool_ref"], b["spoolman_spool_id"]) == ("8", 8)

    await client.patch(f"/api/v1/printers/{pid}", json={"loaded_filaments": [
        {"slot": 0, "type": "PLA", "spoolman_spool_id": "7", "inventory": INV7},                             # both, consistent
        {"slot": 1, "type": "PETG", "spoolman_spool_id": "9", "inventory": {"provider": "spoolman", "spool_ref": "8"}}]})   # old client re-link
    a, b = await _slots(client, pid)
    assert a["inventory"] == INV7 and b["inventory"]["spool_ref"] == "9"


async def test_a_patch_that_omits_a_slot_drops_it_and_one_that_keeps_it_keeps_its_binding(client, create_printer):
    pid = await create_printer(loaded_filaments=[{"slot": 0, "spoolman_spool_id": "7"}, {"slot": 1, "spoolman_spool_id": "8"}])
    await client.patch(f"/api/v1/printers/{pid}", json={"loaded_filaments": [{"slot": 1, "spoolman_spool_id": "8"}]})
    (only,) = await _slots(client, pid)
    assert only["slot"] == 1 and only["inventory"]["spool_ref"] == "8"
    await client.patch(f"/api/v1/printers/{pid}", json={"name": "renamed"})                                   # not sent: untouched
    assert (await _slots(client, pid))[0]["inventory"]["spool_ref"] == "8"


async def test_a_binding_to_another_provider_survives_an_old_client_roundtrip(client, create_printer):
    pid = await create_printer(loaded_filaments=[{"slot": 0, "type": "PLA", "inventory": {"provider": "local", "spool_ref": "3"}}])
    stored = (await _slots(client, pid))[0]
    assert stored["inventory"] == {"provider": "local", "spool_ref": "3"} and stored.get("spoolman_spool_id") is None
    # an old client reads the slot and writes the object back without understanding `inventory`
    await client.patch(f"/api/v1/printers/{pid}", json={"loaded_filaments": [{"slot": 0, "type": "PETG", "spoolman_spool_id": None}]})
    assert (await _slots(client, pid))[0]["inventory"] == {"provider": "local", "spool_ref": "3"}


# --- AMS reports (this test fails against the old two-named-keys merge) ----------------------------------------------------------------

async def test_an_ams_report_preserves_every_themis_owned_slot_key(client, create_printer, session_factory):
    pid = await create_printer(configured=False, loaded_filaments=[
        {"slot": 0, "type": "PLA", "filament_profile": "PLA @P1S", "spoolman_spool_id": "7"}])
    printer_manager.set_session_factory(session_factory)
    printer_manager._on_state_broadcast = None

    await printer_manager.on_filament_change(pid, [{"slot": 0, "type": "PETG", "color": "#00FF00", "filament_id": "GFA01"},
                                              {"slot": 1, "type": "PLA", "color": "#FFFFFF", "filament_id": "GFA00"}])

    s0, s1 = await _slots(client, pid)
    assert (s0["type"], s0["filament_id"]) == ("PETG", "GFA01")                          # hardware facts come from the report
    assert (s0["filament_profile"], s0["spoolman_spool_id"], s0["inventory"]) == ("PLA @P1S", "7", INV7)   # links survive
    assert "inventory" not in s1 and not s1.get("spoolman_spool_id")                      # a new slot starts unbound


async def test_an_ams_report_replaces_the_whole_tuple_hardware_wins(client, create_printer, session_factory):
    pid = await create_printer(configured=False, loaded_filaments=[
        {"slot": 0, "type": "PLA", "subtype": "silk", "manufacturer": "Acme", "color": "#FF0000", "spoolman_spool_id": "7"}])
    printer_manager.set_session_factory(session_factory)
    printer_manager._on_state_broadcast = None

    await printer_manager.on_filament_change(pid, [{"slot": 0, "type": "PETG", "subtype": "standard", "manufacturer": None, "color": "#00FF00"}])

    (s0,) = await _slots(client, pid)
    assert (s0["manufacturer"], s0["type"], s0["subtype"], s0["color"]) == (None, "PETG", "standard", "#00FF00")
    assert s0["inventory"] == INV7                                                       # only the Themis-owned links survive


async def test_laminus_confirm_remap_keeps_the_inventory_binding_it_spreads(client, create_printer):
    from tests.api.test_laminus_api import _confirm, _park, _pending
    pid = await create_printer(loaded_filaments=[{"slot": 0, "type": "PLA", "filament_profile": "Old PLA", "spoolman_spool_id": "7"}])
    sync = _park(_pending(printers=[{"field": "filament_profile", "stale_value": "Old PLA", "required": False, "options_kind": "filament",
                                     "affected_printer_ids": [pid], "affected_printer_names": ["P1S"], "affected_slots": [0]}]))

    resp = await _confirm(client, sync, printers=[{"field": "filament_profile", "stale_value": "Old PLA", "new_value": "New PLA"}])

    assert resp.status_code == 200, resp.text
    slot = (await _slots(client, pid))[0]
    assert slot["filament_profile"] == "New PLA" and slot["inventory"] == INV7 and slot["spoolman_spool_id"] == "7"


async def test_a_new_client_rebind_keeps_the_legacy_spool_id_an_int(client, create_printer):
    pid = await create_printer(loaded_filaments=[{"slot": 0, "spoolman_spool_id": 7}])
    await client.patch(f"/api/v1/printers/{pid}", json={"loaded_filaments": [
        {"slot": 0, "inventory": {"provider": "spoolman", "spool_ref": "12"}}]})
    (slot,) = await _slots(client, pid)
    assert slot["spoolman_spool_id"] == 12 and isinstance(slot["spoolman_spool_id"], int)


# --- a multicolor spool on a slot the printer reports as one hex (BIZ-444) -----------------------------------------------------------

RGP, FADE = "#FF0000,#D4AF37,#FFC0CB", "#FF0000>#0000FF"
RED, GREEN = "#FF0000", "#00FF00"


def _spool(ref, color):
    return InvSpool(ref=ref, material_ref="m" + ref, material=InvMaterial(ref="m" + ref, name="x", material="PLA", subtype="silk",
                                                                          color_hex=color, vendor="Acme"))


class _Rig:
    """A printer with one hardware-reported position, driven through the real report, PATCH and matching paths."""

    def __init__(self, client, session_factory, pid):
        self.client, self.factory, self.pid = client, session_factory, pid
        self.tray = {"type": "PLA", "subtype": "silk", "manufacturer": None, "color": RED}
        self.inventory = FakeInventoryProvider(spools=[_spool("7", RGP), _spool("8", RED), _spool("9", None), _spool("10", FADE)])

    async def report(self, **changes):
        self.tray = {**self.tray, **changes}
        async with self.factory() as session:
            await printer_topology.refresh_device(session, self.pid)

    async def slot(self):
        (slot,) = await _slots(self.client, self.pid)
        return slot

    async def patch(self, slot, **changes):
        resp = await self.client.patch(f"/api/v1/printers/{self.pid}", json={"loaded_filaments": [{**slot, **changes}]})
        assert resp.status_code == 200, resp.text

    async def pick(self, ref, color):
        """What the spool picker sends."""
        await self.patch(await self.slot(), color=color, inventory={"provider": "spoolman", "spool_ref": ref})

    async def eligible(self, color):
        loaded = await _slots(self.client, self.pid)
        ask = SimpleNamespace(ask_manufacturer=None, ask_type="PLA", ask_subtype="any", ask_color=color)
        return fm.evaluate(ask, loaded, await fm.conflicts_for(loaded)).eligible


@pytest.fixture
async def rig(client, create_printer, session_factory, monkeypatch):
    out = _Rig(client, session_factory, await create_printer(configured=False, loaded_filaments=[]))
    await use_provider(out.inventory, plugin_id="spoolman")
    monkeypatch.setattr(printer_manager, "_on_state_broadcast", None)
    monkeypatch.setattr(printer_manager, "_session_factory", None)          # a PATCH must be right by itself, not after a re-read
    monkeypatch.setitem(printer_manager._clients, out.pid, SimpleNamespace(connected=True, get_capabilities=PrinterCapabilities, refresh_topology=lambda _config: {
        "tools": [{"id": "T0", "nozzle_mm": 0.4}], "swapping": False, "positions": [{"id": "0", "filament": out.tray if out.tray["type"] else None, "reported": True}]}))
    await out.report()
    return out


@pytest.mark.parametrize(("ref", "colors"), [("7", RGP), ("10", FADE)])
async def test_a_bound_multicolor_spool_matches_only_its_own_color_set(rig, ref, colors):
    await rig.pick(ref, colors)
    for _ in range(2):                                                                   # as saved, then as reported again
        assert await rig.eligible(colors) and await rig.eligible(None)
        assert not await rig.eligible(RED) and not await rig.eligible("red")             # the color set is the required match
        await rig.report()
    for wrong in ({"color": GREEN}, {"type": "PETG"}, {"manufacturer": "Other"}):
        before = dict(rig.tray)
        await rig.report(**wrong)
        assert not await rig.eligible(colors) and not await rig.eligible(None), wrong
        await rig.report(**before)
        assert await rig.eligible(colors), "reported right again: no rebind needed"


async def test_picking_a_spool_without_the_reported_color_conflicts_at_once(rig):
    await rig.report(color=GREEN)
    await rig.pick("7", RGP)
    assert (await rig.slot())["color"] == GREEN and not await rig.eligible(RGP)


async def test_unbinding_a_multicolor_spool_goes_back_to_the_reported_color(rig):
    await rig.pick("7", RGP)
    await rig.patch(await rig.slot(), inventory=None)                                     # the color is sent back as it was read
    slot = await rig.slot()
    assert slot["color"] == RED and "reported_color" not in slot
    assert await rig.eligible(RED) and not await rig.eligible(RGP)


@pytest.mark.parametrize("ref", ["8", "9"])                                               # a red spool; one with no color on record
async def test_rebinding_with_the_old_spools_color_echoed_does_not_keep_it(rig, ref):
    await rig.pick("7", RGP)
    await rig.patch(await rig.slot(), inventory={"provider": "spoolman", "spool_ref": ref})
    for _ in range(2):
        assert await rig.eligible(RED) and not await rig.eligible(RGP)
        await rig.report()


async def test_saving_a_form_read_during_a_wrong_report_keeps_the_spools_colors(rig):
    await rig.pick("7", RGP)
    await rig.report(color=GREEN)
    stale = await rig.slot()
    await rig.report(color=RED)
    await rig.patch(stale)
    assert (await rig.slot())["color"] == RGP and await rig.eligible(RGP)


async def test_colors_edited_in_the_inventory_after_binding_apply_at_the_next_report(rig):
    await rig.pick("8", RED)
    rig.inventory.spools["8"] = _spool("8", RGP)
    await rig.report()
    assert await rig.eligible(RGP) and not await rig.eligible(RED)
    rig.inventory.spools["8"] = _spool("8", RED)
    await rig.report()
    assert await rig.eligible(RED) and not await rig.eligible(RGP)


async def test_a_reported_slots_color_edited_by_hand_still_holds_until_the_next_report(rig):
    await rig.patch(await rig.slot(), color=GREEN)
    assert (await rig.slot())["color"] == GREEN
    await rig.report()
    assert (await rig.slot())["color"] == RED


async def test_the_print_record_keeps_the_hex_the_printer_reported(rig):
    from app.services.print_record import _filaments
    await rig.pick("7", RGP)
    config = SimpleNamespace(slot_plan=[{"model_filament": None, "slot": 0}], filament_profile=None)
    assert _filaments(config, [await rig.slot()])[0]["reported"]["color"] == RED


async def _outage(rig, monkeypatch):
    async def down():
        raise RuntimeError("inventory down")
    monkeypatch.setattr(rig.inventory, "list_spools", down)


async def _archived(rig, monkeypatch):
    del rig.inventory.spools["7"]


async def _switched_off(rig, monkeypatch):
    await plugin_host.set_provider(CAPABILITY, None)


@pytest.mark.parametrize("lose", [_outage, _archived, _switched_off])
async def test_a_multicolor_spool_the_inventory_can_not_show_never_becomes_a_red_one(rig, monkeypatch, lose):
    await rig.pick("7", RGP)
    await lose(rig, monkeypatch)
    for step in (rig.report, lambda: rig.report(color="#D4AF37"), lambda: rig.report(color=RED)):
        await step()
        assert await rig.eligible(RGP) and not await rig.eligible(RED)
    await rig.patch(await rig.slot(), name="renamed")
    assert await rig.eligible(RGP) and not await rig.eligible(RED)
    for away in ({"type": ""}, {"color": GREEN}):                                         # the tray emptied; a wrong report
        before = dict(rig.tray)
        await rig.report(**away)
        await rig.report()
        await rig.report(**before)
        assert await rig.eligible(RGP) and not await rig.eligible(RED), away
    await rig.patch(await rig.slot(), inventory=None)                                     # unbound: the hex again
    assert await rig.eligible(RED) and not await rig.eligible(RGP)


async def test_an_edit_made_while_the_inventory_is_read_is_not_lost(rig, monkeypatch):
    await rig.pick("7", RGP)
    read_spools = rig.inventory.list_spools

    def editing(**values):
        async def list_spools():
            async with rig.factory() as session:
                await session.execute(update(Printer).where(Printer.id == rig.pid).values(**values))
                await session.commit()
            return await read_spools()
        return list_spools

    slot = await rig.slot()
    monkeypatch.setattr(rig.inventory, "list_spools", editing(loaded_filaments=[{**slot, "filament_profile": "Silk"}]))
    await rig.report()
    assert (await rig.slot())["filament_profile"] == "Silk"                                # the topology refresh
    monkeypatch.setattr(rig.inventory, "list_spools", editing(loaded_filaments=[{**slot, "reported_color": "#D4AF37"}]))
    await rig.patch(slot, inventory=None)
    assert (await rig.slot())["color"] == "#D4AF37"                                        # the PATCH: unbound against the newest report


async def test_binding_to_an_empty_slot_and_a_differing_single_color_keep_what_was_sent(rig):
    await rig.pick("8", "#0000FF")
    assert (await rig.slot())["color"] == "#0000FF"                                        # a single-color pick holds until the next report
    await rig.report(color="")
    await rig.pick("7", RGP)
    assert (await rig.slot())["color"] == RGP
    await _archived(rig, None)
    await rig.report(color=RED)
    assert await rig.eligible(RGP) and not await rig.eligible(RED)
