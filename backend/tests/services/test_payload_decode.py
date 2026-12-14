"""Per-vendor decode of printer status payloads (E2): a field that fails validation is dropped (as if the printer had not sent it)
and logged, throttled per (printer, field); its siblings still apply; a payload that is not an object is dropped whole.
Each test fails if the decode is removed (the old code raised on, or stored, the malformed value)."""
import json
import logging
from unittest.mock import MagicMock

import pytest

from app.plugins._protocols.payload import PayloadWarnings, decode_payload
from app.plugins._protocols.moonraker.status import MoonrakerStatus
from app.plugins.bambu.client import BambuMQTTClient
from app.plugins.elegoo_centauri.client import ElegooCentauriClient
from app.plugins.moonraker.client import MoonrakerClient
from app.plugins.snapmaker.client import SnapmakerExtendedClient


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def drops(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "dropped malformed payload field" in r.getMessage()]


def moonraker():
    c = MoonrakerClient(ip_address="192.0.2.30", toolheads=1)
    c._payload_warnings.clock = Clock()
    return c


def snapmaker():
    c = SnapmakerExtendedClient(ip_address="192.0.2.31")
    c._payload_warnings.clock = Clock()
    return c


def bambu():
    c = BambuMQTTClient(ip_address="192.0.2.32", serial_number="01P00A123456789", access_code="12345678")
    c._client = MagicMock()
    c._payload_warnings.clock = Clock()
    return c


def elegoo():
    c = ElegooCentauriClient(ip_address="192.0.2.33")
    c._payload_warnings.clock = Clock()
    return c


# --- the shared decoder ---------------------------------------------------------------------------------------------

def test_decoder_returns_the_original_dict_untouched_when_well_formed(caplog):
    data = {"fan": {"speed": 0.5}, "unknown": [1, 2]}
    model, cleaned = decode_payload(MoonrakerStatus, data, printer="p", warnings=PayloadWarnings(logging.getLogger("t")))
    assert model is not None and model.fan is not None and model.fan.speed == 0.5
    assert cleaned is data
    assert drops(caplog) == []


def test_decoder_drops_only_the_bad_field_and_never_mutates_the_input(caplog):
    caplog.set_level(logging.WARNING)
    data = {"fan": {"speed": "fast"}, "heater_bed": {"temperature": 60.0, "target": [1]}}
    model, cleaned = decode_payload(MoonrakerStatus, data, printer="p", warnings=PayloadWarnings(logging.getLogger("t")))
    assert cleaned == {"fan": {}, "heater_bed": {"temperature": 60.0}}
    assert model is not None and model.heater_bed is not None and model.heater_bed.temperature == 60.0
    assert data["fan"] == {"speed": "fast"}
    assert len(drops(caplog)) == 2


def test_decoder_warning_truncates_a_long_value(caplog):
    caplog.set_level(logging.WARNING)
    decode_payload(MoonrakerStatus, {"fan": {"speed": "x" * 500}}, printer="p", warnings=PayloadWarnings(logging.getLogger("t")))
    assert len(drops(caplog)[0]) < 250 and "..." in drops(caplog)[0]


# --- Moonraker ------------------------------------------------------------------------------------------------------

def test_moonraker_well_formed_status_sets_the_same_state():
    c = moonraker()
    c._apply_status({
        "webhooks": {"state": "ready", "state_message": "Printer is ready"},
        "print_stats": {"state": "printing", "filename": "cube.gcode", "print_duration": 120, "message": "",
                        "info": {"current_layer": 5, "total_layer": 100}},
        "display_status": {"progress": 0.25},
        "heater_bed": {"temperature": 60, "target": 60.0},
        "extruder": {"temperature": 215.5, "target": 220},
        "toolhead": {"extruder": "extruder"},
        "fan": {"speed": "0.5"},                      # float() accepted a numeric string before; it still does
    })
    s = c.state
    assert (s.klippy_state, s.klippy_message) == ("ready", "Printer is ready")
    assert (s.print_state, s.filename, s.print_duration, s.print_message) == ("printing", "cube.gcode", 120, None)
    assert (s.layer_num, s.total_layers, s.progress) == (5, 100, 0.25)
    assert (s.bed_temp, s.bed_target, s.extruder_temps, s.extruder_targets) == (60, 60.0, [215.5], [220])
    assert type(s.bed_temp) is int and type(s.fan_speed) is float and s.fan_speed == 0.5


def test_moonraker_drops_one_malformed_field_and_keeps_its_siblings(caplog):
    caplog.set_level(logging.WARNING)
    c = moonraker()
    c._apply_status({"heater_bed": {"temperature": "hot", "target": 60.0},
                     "print_stats": {"state": "printing", "filename": "cube.gcode"},
                     "extruder": {"temperature": 215.0}})
    assert c.state.bed_temp == 0.0                      # dropped: the field keeps what it had
    assert c.state.bed_target == 60.0                   # sibling applied
    assert (c.state.print_state, c.state.filename) == ("printing", "cube.gcode")
    assert c.state.extruder_temps == [215.0]
    [msg] = drops(caplog)
    assert "Moonraker 192.0.2.30" in msg and "heater_bed.temperature" in msg and "'hot'" in msg
    assert "hot" not in json.dumps(c.state.raw)         # `raw` is the cleaned payload


def test_moonraker_bad_extruder_field_is_named_and_dropped(caplog):
    caplog.set_level(logging.WARNING)
    c = moonraker()
    c._apply_status({"extruder": {"temperature": None, "target": 200.0}})
    assert c.state.extruder_targets == [200.0] and c.state.extruder_temps == [0.0]
    assert "extruder.temperature" in drops(caplog)[0]


def test_moonraker_warning_is_throttled_per_field_with_a_suppressed_count(caplog):
    caplog.set_level(logging.WARNING)
    c = moonraker()
    clock = c._payload_warnings.clock
    bad = {"heater_bed": {"temperature": "hot"}, "fan": {"speed": "fast"}}
    for _ in range(3):
        c._apply_status(bad)
    assert len(drops(caplog)) == 2                      # one per field, not per message
    clock.now += 599
    c._apply_status(bad)
    assert len(drops(caplog)) == 2
    clock.now += 2                                      # past the 10 minute interval
    c._apply_status(bad)
    again = drops(caplog)[2:]
    assert len(again) == 2 and all("(3 similar suppressed" in m for m in again)


def test_moonraker_non_object_status_is_dropped_whole(caplog):
    caplog.set_level(logging.WARNING)
    c = moonraker()
    c._apply_status(["not", "an", "object"])
    assert c.state.raw == {} and c.state.print_state == "standby"
    assert "not a JSON object" in drops(caplog)[0]


def test_moonraker_bad_status_inside_a_query_reply_does_not_stop_the_rest_of_the_reply(caplog):
    caplog.set_level(logging.WARNING)
    c = moonraker()
    c._on_ws_message(None, json.dumps({"id": 1, "result": {"klippy_state": "ready", "status": "oops"}}))
    assert c.state.klippy_ready is True
    assert "status" in drops(caplog)[0]


# --- Snapmaker ------------------------------------------------------------------------------------------------------

_CFG = {"filament_exist": [False, True, True, True], "filament_type": ["NONE", "PLA", "PETG", "TPU"],
        "filament_vendor": ["NONE", "Generic", "Snapmaker", "NONE"], "filament_sub_type": ["", "", "", ""],
        "filament_color_rgba": ["", "8C9099FF", "112233FF", "519F61FF"]}


def test_snapmaker_well_formed_task_config_gives_the_same_trays():
    c = snapmaker()
    c._apply_status({"print_task_config": _CFG})
    assert [t["type"] for t in c.state.trays] == ["", "PLA", "PETG", "TPU"]
    assert c.state.trays[2]["manufacturer"] == "Snapmaker" and c.state.trays[3]["color"] == "#519F61"
    assert c.state.task_config == _CFG


def test_snapmaker_drops_a_malformed_list_and_keeps_the_other_tool_data(caplog):
    caplog.set_level(logging.WARNING)
    c = snapmaker()
    c._apply_status({"print_task_config": {**_CFG, "filament_color_rgba": "8C9099FF"}, "heater_bed": {"temperature": 55.0}})
    assert [t["type"] for t in c.state.trays] == ["", "PLA", "PETG", "TPU"]     # types and makers survive
    assert all(t["color"] == "" for t in c.state.trays)                         # colours absent, as if never sent
    assert "filament_color_rgba" not in c.state.task_config
    assert c.state.bed_temp == 55.0
    assert "Snapmaker 192.0.2.31" in drops(caplog)[0] and "print_task_config.filament_color_rgba" in drops(caplog)[0]


def test_snapmaker_malformed_notification_keeps_the_previous_value(caplog):
    caplog.set_level(logging.WARNING)
    c = snapmaker()
    c._apply_status({"print_task_config": _CFG})
    c._apply_status({"print_task_config": {"filament_type": 7}})
    assert [t["type"] for t in c.state.trays] == ["", "PLA", "PETG", "TPU"]
    assert len(drops(caplog)) == 1


def test_snapmaker_warning_is_throttled(caplog):
    caplog.set_level(logging.WARNING)
    c = snapmaker()
    for _ in range(4):
        c._apply_status({"print_task_config": {"filament_type": 7}})
    assert len(drops(caplog)) == 1
    c._payload_warnings.clock.now += 601
    c._apply_status({"print_task_config": {"filament_type": 7}})
    assert "(3 similar suppressed" in drops(caplog)[1]


def test_snapmaker_non_object_task_config_is_dropped(caplog):
    caplog.set_level(logging.WARNING)
    c = snapmaker()
    c._apply_status({"print_task_config": "garbage"})
    assert c.state.trays == [] and c.state.task_config == {}
    assert len(drops(caplog)) == 1


# --- Bambu ----------------------------------------------------------------------------------------------------------

_BAMBU = {"print": {
    "gcode_state": "RUNNING", "stg_cur": 0, "subtask_name": "benchy", "mc_percent": 42, "mc_remaining_time": "30",
    "layer_num": 12, "total_layer_num": "100", "nozzle_temper": 215.4, "bed_temper": "60.0", "chamber_temper": 31,
    "cooling_fan_speed": "15", "big_fan1_speed": 8, "big_fan2_speed": 0, "hms": [{"attr": 1, "code": 2}],
    "nozzle_diameter": "0.4",
    "ams": {"tray_now": "1", "ams": [{"id": "0", "tray": [
        {"id": "0", "tray_type": "PLA", "tray_sub_brands": "PLA Basic", "tray_color": "FF0000FF", "tray_info_idx": "GFA00"},
        {"id": "1", "tray_type": "PETG", "tray_color": "000000FF"}]}]},
    "vt_tray": {"id": "254", "tray_type": "TPU", "tray_color": "00FF00FF"},
}}


def test_bambu_well_formed_report_sets_the_same_state():
    c = bambu()
    c._handle_message(json.loads(json.dumps(_BAMBU)))
    s = c.state
    assert (s.state, s.stg_cur, s.current_print, s.progress, s.remaining_time) == ("RUNNING", 0, "benchy", 42.0, 30)
    assert (s.layer_num, s.total_layers) == (12, 100)
    assert s.temperatures == {"nozzle": 215.4, "bed": 60.0, "chamber": 31.0}
    assert (s.fan_model, s.fan_aux, s.fan_box) == (100, 53, 0)
    assert s.hms_errors == [{"attr": 1, "code": 2}] and s.ams_tray_now == 1
    assert [(t["slot"], t["type"], t["color"]) for t in s.ams_trays] == [(0, "PLA", "#FF0000"), (1, "PETG", "#000000"), (254, "TPU", "#00FF00")]
    assert s.raw_data == _BAMBU
    assert c._topology_report["nozzle_diameter"] == "0.4"


def test_bambu_drops_one_malformed_field_and_keeps_its_siblings(caplog):
    caplog.set_level(logging.WARNING)
    c = bambu()
    payload = json.loads(json.dumps(_BAMBU))
    payload["print"]["mc_percent"] = "n/a"
    payload["print"]["ams"]["ams"][0]["tray"][1]["tray_type"] = {"x": 1}
    c._handle_message(payload)
    assert c.state.progress == 0.0                                  # dropped
    assert (c.state.state, c.state.layer_num, c.state.current_print) == ("RUNNING", 12, "benchy")
    assert c.state.temperatures["nozzle"] == 215.4
    assert [t["type"] for t in c.state.ams_trays] == ["PLA", "TPU"]  # the bad tray's type is absent -> empty slot; others stay
    assert "mc_percent" in "".join(drops(caplog)) and "print.ams.ams.0.tray.1.tray_type" in "".join(drops(caplog))
    assert "n/a" not in json.dumps(c.state.raw_data)


def test_bambu_tray_with_a_malformed_id_is_skipped_not_filed_under_slot_zero(caplog):
    caplog.set_level(logging.WARNING)
    c = bambu()
    c._handle_message({"print": {"ams": {"ams": [{"id": "0", "tray": [
        {"id": "x", "tray_type": "PLA"}, {"id": 0, "tray_type": "PETG"}]}]}}})
    assert [(t["slot"], t["type"]) for t in c.state.ams_trays] == [(0, "PETG")]
    assert "print.ams.ams.0.tray.0.id" in "".join(drops(caplog))
    c._handle_message({"print": {"ams": {"ams": [{"id": "0", "tray": [{"tray_type": "PLA"}]}]}}})   # a MISSING id is still slot 0
    assert [(t["slot"], t["type"]) for t in c.state.ams_trays] == [(0, "PLA")]


def test_bambu_warning_is_throttled_per_field(caplog):
    caplog.set_level(logging.WARNING)
    c = bambu()
    for _ in range(5):
        c._handle_message({"print": {"mc_percent": "n/a", "layer_num": "x"}})
    assert len(drops(caplog)) == 2
    c._payload_warnings.clock.now += 601
    c._handle_message({"print": {"mc_percent": "n/a"}})
    assert "(4 similar suppressed" in drops(caplog)[2]


@pytest.mark.parametrize("payload", [["print"], "print", 7, {"print": "oops"}])
def test_bambu_non_object_payload_is_dropped_without_changing_state(payload, caplog):
    caplog.set_level(logging.WARNING)
    c = bambu()
    c.state.progress = 9.0
    c._handle_message(payload)
    assert c.state.progress == 9.0 and c.state.raw_data == {}
    assert len(drops(caplog)) == 1


def test_bambu_non_object_mqtt_message_is_dropped(caplog):
    caplog.set_level(logging.WARNING)
    c = bambu()
    c._on_message(None, None, MagicMock(payload=b"[1, 2]"))
    assert len(drops(caplog)) == 1


# --- Elegoo ---------------------------------------------------------------------------------------------------------

_ELEGOO = {"Topic": "sdcp/status/BOARD", "Data": {"MainboardID": "BOARD"}, "Status": {
    "CurrentStatus": [1],
    "PrintInfo": {"Status": 13, "ErrorNumber": "0", "Filename": "a.gcode", "TaskId": "t-1", "TotalTicks": "6000", "CurrentTicks": 1500,
                  "TotalLayer": 100, "CurrentLayer": "10", "Progress": 5, "PrintSpeedPct": 120},
    "TempOfNozzle": 210.04, "TempTargetNozzle": "220", "TempOfHotbed": 59.96, "TempTargetHotbed": 60,
    "CurrentFanSpeed": {"ModelFan": 80, "AuxiliaryFan": "60", "BoxFan": 40},
    "LightStatus": {"SecondLight": 1, "RgbLight": [1, 2, 3]},
}}


def test_elegoo_well_formed_status_sets_the_same_state():
    c = elegoo()
    c._on_ws_message(None, json.dumps(_ELEGOO))
    s = c.state
    assert (s.print_state, s.filename, s.task_id, s.mainboard_id) == ("printing", "a.gcode", "t-1", "BOARD")
    assert (s.total_ticks, s.current_ticks, s.progress) == (6000.0, 1500.0, 25.0)
    assert (s.total_layers, s.layer_num, s.print_speed_pct) == (100, 10, 120)
    assert s.temperatures == {"nozzle": 210.0, "nozzle_target": 220.0, "bed": 60.0, "bed_target": 60.0}
    assert (s.fan_model, s.fan_aux, s.fan_box) == (80, 60, 40)
    assert s.chamber_light is True and s.rgb_light == [1, 2, 3] and s.raw == _ELEGOO


def test_elegoo_drops_one_malformed_field_and_keeps_its_siblings(caplog):
    caplog.set_level(logging.WARNING)
    c = elegoo()
    msg = json.loads(json.dumps(_ELEGOO))
    msg["Status"]["PrintInfo"]["TotalLayer"] = "many"
    msg["Status"]["TempOfNozzle"] = None
    c._on_ws_message(None, json.dumps(msg))
    assert c.state.total_layers is None                              # dropped -> default, as when absent
    assert (c.state.layer_num, c.state.filename, c.state.print_state) == (10, "a.gcode", "printing")
    assert c.state.temperatures == {"nozzle_target": 220.0, "bed": 60.0, "bed_target": 60.0}
    assert c.state.fan_box == 40
    text = "".join(drops(caplog))
    assert "Elegoo 192.0.2.33" in text and "Status.PrintInfo.TotalLayer" in text and "Status.TempOfNozzle" in text


def test_elegoo_warning_is_throttled(caplog):
    caplog.set_level(logging.WARNING)
    c = elegoo()
    bad = json.dumps({"Status": {"CurrentStatus": [0], "TempOfNozzle": "hot"}})
    for _ in range(3):
        c._on_ws_message(None, bad)
    assert len(drops(caplog)) == 1
    c._payload_warnings.clock.now += 601
    c._on_ws_message(None, bad)
    assert "(2 similar suppressed" in drops(caplog)[1]


@pytest.mark.parametrize("message", ["[1, 2]", '"text"', "7", json.dumps({"Topic": "sdcp/status/B", "Status": "oops"})])
def test_elegoo_non_object_payload_is_dropped_without_changing_state(message, caplog):
    caplog.set_level(logging.WARNING)
    c = elegoo()
    c.state.mainboard_id = "KEEP"
    c._on_ws_message(None, message)
    assert c.state.mainboard_id == "KEEP" and c.state.print_state == "standby" and c.state.raw == {}
    assert len(drops(caplog)) == 1


def test_elegoo_malformed_attribute_is_dropped_but_siblings_apply(caplog):
    caplog.set_level(logging.WARNING)
    c = elegoo()
    c._on_ws_message(None, json.dumps({"Topic": "sdcp/attributes/B", "Attributes": {"MachineName": ["x"], "FirmwareVersion": "V1.2"}}))
    assert c.state.firmware_version == "V1.2" and c.state.machine_name is None
    assert "Attributes.MachineName" in drops(caplog)[0]
