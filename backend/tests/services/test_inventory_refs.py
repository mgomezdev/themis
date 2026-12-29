"""The provider-namespaced ref normalizer (BIZ-217): slot dual-write resolution, AMS key preservation, material asks."""

import pytest

from app.plugins.capabilities.filament_inventory import InvMaterial, InvSpool
from app.services.inventory import refs
from tests.fake_providers import FakeInventoryProvider
from tests.inventory_helpers import use_provider

INV = {"provider": "spoolman", "spool_ref": "7"}


# --- normalize_slot ----------------------------------------------------------------------------------------------------------

def test_an_old_client_that_only_sends_the_legacy_key_gets_the_namespaced_binding():
    assert refs.normalize_slot({"slot": 0, "spoolman_spool_id": 7}) == {"slot": 0, "spoolman_spool_id": 7, "inventory": INV}
    assert refs.normalize_slot({"slot": 0, "spoolman_spool_id": "7"})["inventory"] == INV


def test_a_new_client_that_only_sends_inventory_gets_the_legacy_key_mirrored_for_the_legacy_provider():
    assert refs.normalize_slot({"slot": 0, "inventory": INV}) == {"slot": 0, "inventory": INV, "spoolman_spool_id": 7}


def test_reported_is_hardware_owned_a_client_can_neither_claim_nor_clear_it():
    assert "reported" not in refs.normalize_slot({"slot": 0, "type": "PLA", "reported": True})                          # hand-entered stays so
    assert "reported" not in refs.normalize_slot({"slot": 0, "type": "PLA", "reported": True}, previous={"slot": 0})
    assert refs.normalize_slot({"slot": 0, "type": "PLA", "reported": False}, previous={"slot": 0, "reported": True})["reported"] is True
    assert refs.normalize_slot({"slot": 0, "type": "PLA"}, previous={"slot": 0, "reported": True})["reported"] is True


def test_a_binding_to_another_provider_clears_the_legacy_key():
    out = refs.normalize_slot({"slot": 0, "spoolman_spool_id": 7, "inventory": {"provider": "local", "spool_ref": "3"}},
                              previous={"slot": 0, "spoolman_spool_id": 7, "inventory": INV})
    assert out["inventory"] == {"provider": "local", "spool_ref": "3"} and out["spoolman_spool_id"] is None


def test_both_keys_consistent_is_a_no_op_and_keeps_the_legacy_value_type():
    slot = {"slot": 1, "spoolman_spool_id": 7, "inventory": INV}
    assert refs.normalize_slot(slot, previous=dict(slot)) == slot


def test_an_old_client_echoing_the_stale_inventory_but_editing_the_legacy_key_wins():
    """The frontend reads a slot (with `inventory`), changes `spoolman_spool_id`, and sends the whole object back."""
    prev = {"slot": 0, "spoolman_spool_id": "7", "inventory": INV}
    out = refs.normalize_slot({"slot": 0, "spoolman_spool_id": "9", "inventory": INV}, previous=prev)
    assert out["inventory"] == {"provider": "spoolman", "spool_ref": "9"} and out["spoolman_spool_id"] == "9"


def test_an_old_client_unlinking_through_the_legacy_key_unlinks_the_namespaced_binding_too():
    prev = {"slot": 0, "spoolman_spool_id": "7", "inventory": INV}
    out = refs.normalize_slot({"slot": 0, "spoolman_spool_id": None, "inventory": INV}, previous=prev)
    assert "inventory" not in out and out["spoolman_spool_id"] is None


def test_a_new_client_unlinking_with_null_inventory_unlinks_both():
    prev = {"slot": 0, "spoolman_spool_id": "7", "inventory": INV}
    out = refs.normalize_slot({"slot": 0, "inventory": None, "spoolman_spool_id": "7"}, previous=prev)
    assert "inventory" not in out and out["spoolman_spool_id"] is None


def test_when_both_keys_changed_the_inventory_wins():
    prev = {"slot": 0, "spoolman_spool_id": "7", "inventory": INV}
    out = refs.normalize_slot({"slot": 0, "spoolman_spool_id": "9", "inventory": {"provider": "spoolman", "spool_ref": "11"}}, previous=prev)
    assert out["inventory"]["spool_ref"] == "11" and out["spoolman_spool_id"] == 11


def test_an_old_client_cannot_wipe_a_binding_it_cannot_see():
    prev = {"slot": 0, "inventory": {"provider": "local", "spool_ref": "3"}, "spoolman_spool_id": None}
    out = refs.normalize_slot({"slot": 0, "spoolman_spool_id": None}, previous=prev)          # no `inventory` key sent
    assert out["inventory"] == {"provider": "local", "spool_ref": "3"}


def test_slots_without_a_binding_stay_free_of_inventory_keys():
    assert refs.normalize_slot({"slot": 2, "type": "PLA"}) == {"slot": 2, "type": "PLA", "subtype": "standard", "manufacturer": None}
    assert "inventory" not in refs.normalize_slot({"slot": 2, "spoolman_spool_id": "", "inventory": {"provider": "", "spool_ref": ""}})


def test_normalize_slots_matches_stored_slots_by_slot_number_not_position():
    prev = [{"slot": 0, "spoolman_spool_id": "1", "inventory": {"provider": "spoolman", "spool_ref": "1"}},
            {"slot": 1, "spoolman_spool_id": "2", "inventory": {"provider": "spoolman", "spool_ref": "2"}}]
    new = [{"slot": 1, "spoolman_spool_id": "2", "inventory": {"provider": "spoolman", "spool_ref": "2"}},      # reordered, unchanged
           {"slot": 0, "spoolman_spool_id": "5", "inventory": {"provider": "spoolman", "spool_ref": "1"}}]      # old client re-linked slot 0
    out = refs.normalize_slots(new, prev)
    assert [s["inventory"]["spool_ref"] for s in out] == ["2", "5"]
    assert refs.normalize_slots(None) == [] and refs.normalize_slots([]) == []


# --- AMS merge ------------------------------------------------------------------------------------------------------------------

def test_preserve_slot_keys_keeps_every_themis_owned_key_and_takes_the_rest_from_the_report():
    stored = {"slot": 0, "type": "OLD", "filament_profile": "PLA @X", "spoolman_spool_id": "7", "inventory": INV, "extra": "x"}
    fresh = {"slot": 0, "type": "PETG", "color": "#fff", "filament_id": "GFA00"}
    out = refs.preserve_slot_keys(stored, fresh)
    assert out == {"slot": 0, "type": "PETG", "color": "#fff", "filament_id": "GFA00",          # hardware facts from the report
                   "filament_profile": "PLA @X", "spoolman_spool_id": "7", "inventory": INV}   # Themis' links kept
    assert refs.preserve_slot_keys({"slot": 0}, {"slot": 0})["spoolman_spool_id"] is None         # legacy keys always present
    assert "inventory" not in refs.preserve_slot_keys({"slot": 0}, {"slot": 0})


# --- slot_spool_ref ---------------------------------------------------------------------------------------------------------------

async def test_slot_spool_ref_follows_the_active_provider(session_factory):
    slot = {"spoolman_spool_id": "7", "inventory": INV}
    assert refs.slot_spool_ref(slot) is None                                                  # no provider
    await use_provider(FakeInventoryProvider(), plugin_id="spoolman")
    assert refs.slot_spool_ref(slot) == "7"
    assert refs.slot_spool_ref({"spoolman_spool_id": "7"}) == "7"                              # pre-migration slot
    await use_provider(FakeInventoryProvider(), plugin_id="other_inventory")
    assert refs.slot_spool_ref(slot) is None                                                  # never applied to another provider
    assert refs.slot_spool_ref({"inventory": {"provider": "other_inventory", "spool_ref": "3"}}) == "3"
    assert refs.slot_spool_ref(None) is None and refs.slot_spool_ref({}) is None


# --- slot tuple (filament matching) ---------------------------------------------------------------------------------------------------


def test_a_written_slot_always_has_a_subtype_when_it_has_a_type():
    out = refs.normalize_slot({"slot": 0, "type": "PLA+", "color": "#fff"})
    assert (out["type"], out["subtype"], out["manufacturer"]) == ("PLA", "plus", None)
    plain = refs.normalize_slot({"slot": 1, "type": "PETG"})
    assert (plain["type"], plain["subtype"]) == ("PETG", "standard")
    given = refs.normalize_slot({"slot": 2, "type": "PLA", "subtype": "Silk", "manufacturer": " Acme "})
    assert (given["type"], given["subtype"], given["manufacturer"]) == ("PLA", "Silk", "Acme")      # a given subtype wins, text trimmed


def test_an_empty_tool_placeholder_and_a_typeless_slot_get_no_invented_subtype():
    assert "subtype" not in refs.normalize_slot({"slot": 0, "type": "", "empty": True})
    assert refs.normalize_slot({"slot": 1, "type": "", "color": "#fff"}).get("subtype") is None


def test_the_legacy_slot_key_is_an_int_after_a_rebind_when_the_ref_is_numeric():
    out = refs.normalize_slot({"slot": 0, "inventory": {"provider": "spoolman", "spool_ref": "12"}})
    assert out["spoolman_spool_id"] == 12 and isinstance(out["spoolman_spool_id"], int)
    assert refs.normalize_slot({"slot": 0, "inventory": {"provider": "spoolman", "spool_ref": "A-1"}})["spoolman_spool_id"] == "A-1"


# --- a multicolor spool on a slot whose printer reports one hex (BIZ-444) -----------------------------------------------------------

RGP = "#FF0000,#D4AF37,#FFC0CB"                             # red / gold / pink coextrusion
FADE = "#FF0000>#0000FF"


def _reported(color, **kw):
    return {"slot": 0, "type": "PLA", "color": color, "inventory": INV, "reported": True, **kw}


@pytest.mark.parametrize(("spool_color", "reported", "expected"), [
    (RGP, "#D4AF37", RGP),                                  # any of the spool's colors, not only the first
    (RGP, "ffc0cb", RGP),                                   # `#` and case ignored
    (FADE, "#0000FF", FADE),
    ("#FF0000FF,#0000FFFF", "#0000FF", "#FF0000FF,#0000FFFF"),   # Spoolman's alpha digits: printers report RRGGBB
    ("#F00,#00F", "#0000FF", "#F00,#00F"),                  # shorthand
    (RGP, "#00FF00", "#00FF00"),                            # not on the spool: the report stands (and conflicts)
    (RGP, "Rainbow", "Rainbow"),                            # a named color is not one of its hexes
    (RGP, FADE, FADE),
    (FADE, "", ""),
    ("#FF0000", "#FF0000", "#FF0000"),
])
async def test_a_report_of_one_of_the_bound_spools_colors_reads_as_the_whole_spool(session_factory, spool_color, reported, expected):
    await use_provider(FakeInventoryProvider(), plugin_id="spoolman")
    out = refs.with_spool_color(_reported(reported), {"7": spool_color})
    assert out["color"] == expected
    assert refs.reported_color(out) == reported                                                # the hex itself stays known
    assert ("reported_color" in out) == (expected != reported)
    assert out.get("spool_color") == (spool_color if spool_color != "#FF0000" else None)


async def test_only_a_reported_slot_bound_to_that_spool_takes_its_colors(session_factory):
    await use_provider(FakeInventoryProvider(), plugin_id="spoolman")
    for slot in (_reported("#FF0000", reported=False), _reported("#FF0000", inventory={"provider": "spoolman", "spool_ref": "9"}),
                 _reported("#FF0000", inventory={"provider": "other", "spool_ref": "7"})):
        assert refs.with_spool_color(slot, {"7": RGP}) == slot


async def test_a_client_can_not_claim_the_server_owned_colors(session_factory):
    await use_provider(FakeInventoryProvider(), plugin_id="spoolman")
    assert "reported_color" not in refs.normalize_slot({"slot": 0, "color": RGP, "reported_color": "#FF0000"})
    stored = _reported("#FF0000")
    out = refs.normalize_slot({**stored, "reported_color": "#00FF00", "spool_color": RGP}, stored)
    assert "reported_color" not in out and "spool_color" not in out
    assert "spool_color" not in refs.normalize_slot({"slot": 0, "color": RGP, "spool_color": RGP})


async def test_spool_colors_asks_the_provider_only_for_bound_slots(session_factory):
    fake = FakeInventoryProvider(spools=[InvSpool(ref="7", material=InvMaterial(ref="m", name="x", color_hex=RGP)), InvSpool(ref="8")])      # 8: no material on record
    await use_provider(fake, plugin_id="spoolman")
    assert await refs.spool_colors([{"slot": 0}]) == {} == await refs.spool_colors(None) and fake.calls == []
    assert await refs.spool_colors([{"slot": 0, "inventory": INV}]) == {"7": RGP, "8": None}
