"""The U1's per-print bed leveling and flow calibration: what Themis sets before a start, against the virtual U1."""
import pytest

from app.plugins.snapmaker.client import _used_tools
from tests.services.test_moonraker_u1_backlog import u1

GCODE = b"""; start
SET_PRINT_AUTO_BED_LEVELING ENABLE=1
PRINT_START
G1 X1
; filament used [g] = 0.00,12.50,0.00,3.10
"""


def _upload_and_start(server, client) -> dict:
    assert client.upload_file(GCODE, "plate_1.gcode") is True
    assert client.start_print("plate_1.gcode") is True
    return server.objects["print_task_config"]


def test_a_u1_print_levels_and_calibrates_the_tools_it_uses_by_default(monkeypatch):
    server, client = u1(monkeypatch)
    cfg = _upload_and_start(server, client)
    assert cfg["auto_bed_leveling"] is True and cfg["flow_calibrate"] is True
    assert cfg["extruders_used"] == [False, True, False, True]
    assert server.started == ["plate_1.gcode"]
    assert server.files["plate_1.gcode"]["data"] == GCODE          # nothing rewritten while leveling is on


def test_options_off_reach_the_printer_and_the_slicers_leveling_line_is_dropped(monkeypatch):
    server, client = u1(monkeypatch)
    client.apply_options({"bed_leveling": "0", "flow_cali": "0"})
    cfg = _upload_and_start(server, client)
    assert cfg["auto_bed_leveling"] is False and cfg["flow_calibrate"] is False
    sent = server.files["plate_1.gcode"]["data"]
    assert b"SET_PRINT_AUTO_BED_LEVELING" not in sent and b"\nPRINT_START\n" in sent


def test_preferences_are_set_again_for_the_next_print(monkeypatch):
    server, client = u1(monkeypatch)
    _upload_and_start(server, client)
    server.finish_print()
    assert server.objects["print_task_config"]["flow_calibrate"] is False
    assert _upload_and_start(server, client)["flow_calibrate"] is True


def test_a_refused_preference_does_not_stop_the_print(monkeypatch):
    server, client = u1(monkeypatch)
    server.refuse_gcode = "SET_PRINT_"
    _upload_and_start(server, client)
    assert server.started == ["plate_1.gcode"]


@pytest.mark.parametrize("tail,tools", [
    (b"; filament used [g] = 329.22\n", [0]),
    (b"; filament used [g] = 0.00, 0.00, 4.2\n", [2]),
    (b"G1 X1\n", []),
    (b"; filament used [g] = n/a\n", []),
])
def test_used_tools_come_from_the_slicers_footer(tail, tools):
    assert _used_tools(tail) == tools
