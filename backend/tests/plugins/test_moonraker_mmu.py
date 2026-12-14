"""Generic Klipper multi-tool printers: per-tool filament reported by a Happy Hare MMU (BIZ-277)."""
import json
import logging
from unittest.mock import Mock

import pytest

from app.plugins._protocols.moonraker.client import extruder_names
from app.plugins._protocols.moonraker.mmu import positions_from_mmu, trays_from_mmu
from app.plugins.moonraker.client import MoonrakerClient
from tests.virtual_printers import fake_moonraker as fm


def _slot(t: dict) -> tuple:
    return (t["slot"], t.get("empty", False), t["manufacturer"], t["type"], t["subtype"], t["color"])


def test_one_slot_per_tool_from_the_gate_it_maps_to():
    mmu = fm.happy_hare_mmu([
        {"material": "PLA SILK", "vendor": "Acme", "color": "ff0000ff", "name": "Silk Red"},    # hex with alpha -> #RRGGBB
        None,                                                                                   # empty gate
        {"material": "PETG", "vendor": "Generic", "color": "teal"},                             # named color kept; Generic = unknown
        {"material": "PLA+", "vendor": "", "color": "", "status": -1},                          # unknown status keeps its last filament
    ], ttg_map=[2, 0, 1, 3, -1, -2])
    slots = trays_from_mmu(mmu)
    assert [_slot(t) for t in slots] == [
        (0, False, None, "PETG", "standard", "teal"),         # T0 feeds from gate 2 (remapped)
        (1, False, "Acme", "PLA", "silk", "#FF0000"),         # T1 from gate 0
        (2, True, None, "", None, ""),                        # T2 from the empty gate 1
        (3, False, None, "PLA", "plus", ""),
        (4, True, None, "", None, ""),                        # unknown gate
        (5, True, None, "", None, ""),                        # bypass
    ]
    assert slots[1]["name"] == "Silk Red" and slots[0]["name"] == "Generic PETG"


def test_positions_are_reported_and_named_by_tool():
    positions = positions_from_mmu(fm.happy_hare_mmu([{"material": "PLA"}, None]))
    assert [(p["id"], p["filament"] is None, p["reported"]) for p in positions] == [("T0", False, True), ("T1", True, True)]
    assert positions_from_mmu({"num_gates": 2}) == []          # no tool map: nothing reported


def _query(status):
    return Mock(json=lambda: {"result": {"status": status}}, raise_for_status=Mock())


def _settings(tools: int) -> dict:
    return {"extruder": {"nozzle_diameter": .4}, **{f"gcode_macro T{i}": {} for i in range(tools)}}


def test_refresh_uses_the_mmu_over_declared_positions(mocker):
    c = MoonrakerClient("x")
    status = {"configfile": {"settings": _settings(3)},
              "mmu": fm.happy_hare_mmu([{"material": "PLA", "color": "00ff00"}, None, {"material": "ABS"}])}
    get = mocker.patch("httpx.get", return_value=_query(status))
    t = c.refresh_topology({"positions": [{"id": "spool", "filament": {"type": "PETG"}}]})
    assert "mmu" in get.call_args.kwargs["params"]                          # the refresh asks Klipper for it
    assert [(p.id, p.reported, (p.filament or {}).get("type")) for p in t.positions] == [("T0", True, "PLA"), ("T1", True, None),
                                                                                         ("T2", True, "ABS")]
    assert len(t.tools) == 1 and t.swapping


def test_refresh_without_an_mmu_keeps_declared_positions(mocker):
    c = MoonrakerClient("x")
    mocker.patch("httpx.get", return_value=_query({"configfile": {"settings": _settings(1)}}))
    t = c.refresh_topology({"positions": [{"id": "spool", "filament": {"type": "PETG"}}]})
    assert [(p.id, p.reported) for p in t.positions] == [("spool", False)]


def test_mmu_tools_still_need_tool_selection_macros(mocker):
    c = MoonrakerClient("x")
    mocker.patch("httpx.get", return_value=_query({"configfile": {"settings": _settings(1)},
                                                    "mmu": fm.happy_hare_mmu([{"material": "PLA"}, {"material": "PLA"}])}))
    with pytest.raises(ValueError, match="tool-selection"):
        c.refresh_topology({})


@pytest.fixture
def live(monkeypatch):
    from app.plugins._protocols.moonraker.client import MoonrakerClientBase
    c = MoonrakerClient("192.0.2.30")
    fired = {"trays": [], "topology": 0, "locked_at_notify": []}
    monkeypatch.setattr(MoonrakerClientBase, "_fire_trays_change", lambda self, trays: fired["trays"].append(trays))
    def notify():
        fired["topology"] += 1
        fired["locked_at_notify"].append(c._lock.locked())
    c.notify_topology_changed = notify
    return c, fired


def _push(c, **objects):
    c._apply_status(json.loads(fm.status_frame(**objects))["params"][0])


def test_the_mmu_is_subscribed():
    assert "mmu" in MoonrakerClient("x")._subscribe_objects()


def test_a_gate_change_reports_new_slots_and_asks_for_a_topology_refresh(live):
    c, fired = live
    _push(c, mmu=fm.happy_hare_mmu([{"material": "PLA", "color": "ff0000"}]))
    assert [t["color"] for t in fired["trays"][-1]] == ["#FF0000"] and fired["topology"] == 1
    _push(c, mmu={"gate_color": ["0000ff"]})                          # Moonraker sends only the changed fields: merged
    assert [(t["type"], t["color"]) for t in fired["trays"][-1]] == [("PLA", "#0000FF")] and fired["topology"] == 2


def test_print_progress_inside_the_mmu_object_is_not_a_filament_change(live):
    c, fired = live
    _push(c, mmu=fm.happy_hare_mmu([{"material": "PLA"}, {"material": "PETG"}]))
    _push(c, mmu={"action": "Loading", "filament_pos": 7, "tool": 0, "gate": 0})
    _push(c, mmu={"gate_status": [2, 1]})            # unloaded to the buffer on a toolchange: still available, same slots
    _push(c, mmu={"gate_status": [1, 2]})
    assert len(fired["trays"]) == 1 and fired["topology"] == 1
    _push(c, mmu={"gate_status": [0, 2]})            # gate 0 emptied: that is a change
    assert fired["trays"][-1][0]["empty"] is True and fired["topology"] == 2


def test_the_topology_refresh_is_asked_for_outside_the_client_lock(live):
    c, fired = live
    _push(c, mmu=fm.happy_hare_mmu([{"material": "PLA"}]))
    assert fired["locked_at_notify"] == [False]


def test_a_printer_without_an_mmu_reports_nothing(live):
    c, fired = live
    _push(c, print_stats={"state": "printing"})
    assert fired["trays"] == [] and fired["topology"] == 0


def test_an_out_of_range_toolhead_count_is_logged_not_silent(caplog):
    with caplog.at_level(logging.WARNING):
        assert len(extruder_names(12)) == 8
    assert "12" in caplog.text and "Klipper's config" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        extruder_names(3)
    assert caplog.text == ""
