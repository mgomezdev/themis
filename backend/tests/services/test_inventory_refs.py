"""The provider-namespaced ref normalizer (BIZ-217): slot dual-write resolution, AMS key preservation, material asks."""

import pytest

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


def _bound(color, ref="7", **kw):
    return {"slot": 0, "type": "PLA", "color": color, "inventory": {"provider": "spoolman", "spool_ref": ref}, **kw}


def _report(color, **kw):
    return {"slot": 0, "type": "PLA", "color": color, "reported": True, **kw}


@pytest.mark.parametrize(("spool_color", "reported", "expected"), [
    (RGP, "#D4AF37", RGP),                                  # any of the spool's colors, not only the first
    (RGP, "ffc0cb", RGP),                                   # `#` and case ignored
    (FADE, "#0000FF", FADE),
    ("#FF0000FF,#0000FFFF", "#0000FF", "#FF0000FF,#0000FFFF"),   # Spoolman's alpha digits: printers report RRGGBB
    (RGP, "#00FF00", "#00FF00"),                            # not on the spool: the report stands (and conflicts)
    (FADE, "", ""),                                         # nothing reported is not one of its colors
])
def test_a_report_of_one_of_the_bound_spools_colors_reads_as_the_whole_spool(spool_color, reported, expected):
    stored = refs.normalize_slot(_bound(spool_color))
    assert refs.preserve_slot_keys(stored, _report(reported))["color"] == expected


def test_the_spools_colors_return_after_an_empty_slot_or_a_wrong_report():
    slot = refs.normalize_slot(_bound(RGP))
    for color in ("#00FF00", None, "#FF0000"):
        slot = refs.preserve_slot_keys(slot, _report(color))
    assert slot["color"] == RGP


def test_a_single_color_spool_and_an_unbound_slot_take_the_report():
    assert refs.preserve_slot_keys(refs.normalize_slot(_bound("#FF0000")), _report("#0000FF"))["color"] == "#0000FF"
    unbound = refs.normalize_slot({"slot": 0, "type": "PLA", "color": RGP})
    assert refs.preserve_slot_keys(unbound, _report("#FF0000"))["color"] == "#FF0000"


def test_only_a_hardware_report_is_replaced_by_the_spools_colors():
    stored = refs.normalize_slot(_bound(RGP))
    assert refs.preserve_slot_keys(stored, {"slot": 0, "color": "#FF0000", "reported": False})["color"] == "#FF0000"


def test_spool_color_is_server_owned_and_follows_the_binding():
    stored = refs.preserve_slot_keys(refs.normalize_slot(_bound(RGP)), _report("#00FF00"))
    assert stored["color"] == "#00FF00" and stored["spool_color"] == RGP
    echoed = {k: v for k, v in stored.items() if k != "spool_color"}
    assert refs.normalize_slot(echoed, stored)["spool_color"] == RGP                                  # sent back as read: kept
    assert refs.normalize_slot({**stored, **_bound(FADE)}, stored)["spool_color"] == FADE                           # its colors edited, picked again
    assert "spool_color" not in refs.normalize_slot({**stored, **_bound("#0000FF")}, stored)                        # now a single-color spool
    assert "spool_color" not in refs.normalize_slot({**stored, **_bound("#00FF00", ref="9")}, stored)               # another spool
    assert "spool_color" not in refs.normalize_slot({**stored, "inventory": None}, stored)            # unbound
    assert "spool_color" not in refs.normalize_slot({**_bound("#FF0000"), "spool_color": RGP})        # a client can't claim it
    assert "spool_color" not in refs.preserve_slot_keys({"slot": 0}, _report("#FF0000", spool_color=RGP))
