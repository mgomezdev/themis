import json
import pytest
from app.plugins.elegoo_centauri.client import ElegooCentauriClient, ElegooState, _CAMERA_PORT


def _make_client(**kwargs) -> ElegooCentauriClient:
    return ElegooCentauriClient(ip_address="192.168.1.20", **kwargs)


# ---------------------------------------------------------------------------
# Class-level metadata
# ---------------------------------------------------------------------------

def test_printer_type():
    assert ElegooCentauriClient.printer_type == "elegoo_centauri"


def test_connection_fields_has_ip_and_port():
    fields = {f.name: f for f in ElegooCentauriClient.connection_fields()}
    assert "ip_address" in fields
    assert "port" in fields


def test_connection_fields_no_camera_url():
    # camera URL is derived from IP at the known port — not a user input
    field_names = [f.name for f in ElegooCentauriClient.connection_fields()]
    assert "camera_url" not in field_names


def test_port_default_is_3030():
    fields = {f.name: f for f in ElegooCentauriClient.connection_fields()}
    assert fields["port"].default == 3030
    assert fields["port"].required is False


# ---------------------------------------------------------------------------
# Capabilities
# ---------------------------------------------------------------------------

def test_camera_capability_always_true():
    # Centauri Carbon always has a camera at port 3031
    assert _make_client().get_capabilities().camera is True


def test_pause_resume_capability():
    assert _make_client().get_capabilities().pause_resume is True


def test_gcode_not_supported():
    client = _make_client()
    assert client.gcode_supported is False
    assert client.get_capabilities().gcode is False


def test_file_upload_supported():
    assert _make_client().get_capabilities().file_upload is True


def test_chamber_light_supported():
    assert _make_client().get_capabilities().chamber_light is True


# ---------------------------------------------------------------------------
# Initial state
# ---------------------------------------------------------------------------

def test_connected_false_initially():
    assert _make_client().connected is False


def test_initial_print_state_is_standby():
    assert _make_client().state.print_state == "standby"


# ---------------------------------------------------------------------------
# Camera URL
# ---------------------------------------------------------------------------

def test_camera_mjpeg_url_uses_derived_port():
    client = _make_client()
    assert client.camera_mjpeg_url == f"http://192.168.1.20:{_CAMERA_PORT}/video"


def test_camera_mjpeg_url_uses_video_url_when_set():
    client = _make_client()
    with client._lock:
        client.state.video_url = "http://192.168.1.20:3031/video?session=abc"
    assert client.camera_mjpeg_url == "http://192.168.1.20:3031/video?session=abc"


def test_camera_rtsp_url_is_none():
    assert _make_client().camera_rtsp_url is None


# ---------------------------------------------------------------------------
# is_idle / is_printing
# ---------------------------------------------------------------------------

def test_is_idle_when_standby():
    client = _make_client()
    client.state.print_state = "standby"
    assert client.is_idle is True


def test_is_idle_when_complete():
    client = _make_client()
    client.state.print_state = "complete"
    assert client.is_idle is True


def test_is_idle_false_when_printing():
    client = _make_client()
    client.state.print_state = "printing"
    assert client.is_idle is False


def test_is_printing_when_printing():
    client = _make_client()
    client.state.print_state = "printing"
    assert client.is_printing is True


def test_is_printing_when_warming_up():
    client = _make_client()
    client.state.print_state = "warming_up"
    assert client.is_printing is True


def test_is_printing_false_when_paused():
    client = _make_client()
    client.state.print_state = "paused"
    assert client.is_printing is False


# ---------------------------------------------------------------------------
# ElegooState compat shims
# ---------------------------------------------------------------------------

def test_state_shim_maps_print_state_to_norm():
    s = ElegooState()
    s.print_state = "printing"
    assert s.state == "RUNNING"
    s.print_state = "standby"
    assert s.state == "IDLE"
    s.print_state = "complete"
    assert s.state == "FINISH"
    s.print_state = "paused"
    assert s.state == "PAUSE"


def test_state_shim_raw_data_is_none():
    assert ElegooState().raw_data is None


def test_state_shim_current_print():
    s = ElegooState()
    s.filename = "cube.gcode"
    assert s.current_print == "cube.gcode"


def test_state_shim_remaining_time():
    s = ElegooState()
    s.total_ticks = 3600.0   # 60 minutes total
    s.current_ticks = 1800.0  # 30 minutes elapsed
    assert s.remaining_time == 30  # 30 minutes left


# ---------------------------------------------------------------------------
# Status message parsing
# ---------------------------------------------------------------------------

def _status_msg(status_dict: dict) -> dict:
    return {"Status": status_dict, "Topic": "sdcp/status/TESTID"}


def test_parse_status_sets_connected_true():
    client = _make_client()
    client._on_ws_message(None, json.dumps(_status_msg({
        "CurrentStatus": [0],
        "PrintInfo": {},
    })))
    assert client.connected is True


def test_parse_status_idle():
    client = _make_client()
    client._on_ws_message(None, json.dumps(_status_msg({
        "CurrentStatus": [0],
        "PrintInfo": {"Status": 0},
    })))
    assert client.state.print_state == "standby"


def test_parse_status_printing():
    client = _make_client()
    client._on_ws_message(None, json.dumps(_status_msg({
        "CurrentStatus": [1],
        "PrintInfo": {"Status": 13, "Filename": "cube.gcode", "TotalTicks": 3600, "CurrentTicks": 1200},
    })))
    assert client.state.print_state == "printing"
    assert client.state.filename == "cube.gcode"
    assert client.state.progress == pytest.approx(33.33, abs=0.1)


def test_parse_status_complete_from_code_8():
    client = _make_client()
    client._on_ws_message(None, json.dumps(_status_msg({
        "CurrentStatus": [8],
        "PrintInfo": {},
    })))
    assert client.state.print_state == "complete"


def test_parse_status_temperatures():
    client = _make_client()
    client._on_ws_message(None, json.dumps(_status_msg({
        "CurrentStatus": [0],
        "TempOfNozzle": 220.123,
        "TempOfHotbed": 60.456,
        "TempOfBox": 35.789,
        "PrintInfo": {},
    })))
    temps = client.state.temperatures
    assert temps["nozzle"] == pytest.approx(220.1)
    assert temps["bed"] == pytest.approx(60.5)
    assert temps["chamber"] == pytest.approx(35.8)


def test_parse_status_fans():
    client = _make_client()
    client._on_ws_message(None, json.dumps(_status_msg({
        "CurrentStatus": [0],
        "CurrentFanSpeed": {"ModelFan": 75, "AuxiliaryFan": 50},
        "PrintInfo": {},
    })))
    assert client.state.fan_model == 75
    assert client.state.fan_aux == 50


def test_parse_status_lights():
    client = _make_client()
    client._on_ws_message(None, json.dumps(_status_msg({
        "CurrentStatus": [0],
        "LightStatus": {"SecondLight": 1, "RgbLight": [100, 200, 50]},
        "PrintInfo": {},
    })))
    assert client.state.chamber_light is True
    assert client.state.rgb_light == [100, 200, 50]


def test_parse_status_rgb_not_overwritten_when_absent():
    client = _make_client()
    with client._lock:
        client.state.rgb_light = [10, 20, 30]
    # Message with LightStatus but no RgbLight key
    client._on_ws_message(None, json.dumps(_status_msg({
        "CurrentStatus": [0],
        "LightStatus": {"SecondLight": 0},
        "PrintInfo": {},
    })))
    assert client.state.rgb_light == [10, 20, 30]


# ---------------------------------------------------------------------------
# Port coercion (frontend sends strings)
# ---------------------------------------------------------------------------

def test_port_coerced_from_string():
    client = ElegooCentauriClient(ip_address="1.2.3.4", port="3030")
    assert client._port == 3030
    assert isinstance(client._port, int)


# ---------------------------------------------------------------------------
# fan_box field
# ---------------------------------------------------------------------------

def test_elegoo_state_has_fan_box_defaulting_to_zero():
    client = _make_client()
    assert client.state.fan_box == 0


def test_parse_status_msg_reads_box_fan():
    client = _make_client()
    msg = {
        "Status": {
            "CurrentFanSpeed": {"ModelFan": 80, "AuxiliaryFan": 60, "BoxFan": 40},
            "CurrentStatus": [],
            "PrintInfo": {},
        }
    }
    client._parse_status_msg(msg)
    assert client.state.fan_box == 40


def test_parse_status_msg_box_fan_defaults_to_zero_when_absent():
    client = _make_client()
    msg = {
        "Status": {
            "CurrentFanSpeed": {"ModelFan": 80, "AuxiliaryFan": 60},
            "CurrentStatus": [],
            "PrintInfo": {},
        }
    }
    client._parse_status_msg(msg)
    assert client.state.fan_box == 0


# ---------------------------------------------------------------------------
# Serializer — fan fields
# ---------------------------------------------------------------------------

def test_serialize_elegoo_exposes_three_fan_fields():
    from app.plugins.elegoo_centauri.client import serialize_elegoo
    from app.plugins.elegoo_centauri.client import ElegooState
    state = ElegooState()
    state.connected = True
    state.fan_model = 80
    state.fan_aux = 60
    state.fan_box = 40
    result = serialize_elegoo(state, 1)
    assert result["fan_model"] == 80
    assert result["fan_aux"] == 60
    assert result["fan_box"] == 40


def test_serialize_elegoo_no_longer_has_fan_speed():
    from app.plugins.elegoo_centauri.client import serialize_elegoo
    from app.plugins.elegoo_centauri.client import ElegooState
    result = serialize_elegoo(ElegooState(), 1)
    assert "fan_speed" not in result


# ---------------------------------------------------------------------------
# New capability flags
# ---------------------------------------------------------------------------

def test_fan_control_capability():
    assert _make_client().get_capabilities().fan_control is True


def test_temp_control_capability():
    assert _make_client().get_capabilities().temp_control is True


def test_parse_status_reads_the_hardware_speed_key_and_reports_a_finished_print_as_done():
    """Frame shape captured from a real Centauri Carbon at FINISH: PrintSpeedPct (not PrintSpeed), and
    CurrentTicks stops just short of TotalTicks, which used to read as 99.4% with 2 minutes left."""
    client = _make_client()
    client._on_ws_message(None, json.dumps(_status_msg({
        "CurrentStatus": [0],
        "PrintInfo": {"Status": 9, "CurrentLayer": 794, "TotalLayer": 794, "CurrentTicks": 18523.9,
                      "TotalTicks": 18644, "Filename": "", "TaskId": "", "PrintSpeedPct": 130, "Progress": 0},
    })))
    assert client.state.print_state == "complete"
    assert client.state.print_speed_pct == 130
    assert client.state.progress == 100.0
    assert client.state.remaining_time == 0


# ---------------------------------------------------------------------------
# Capability flags, state mapping, serializer, attributes (BIZ-429)
# ---------------------------------------------------------------------------

def test_capability_snapshot():
    """Every flag, pinned: a flag must match what the client actually does (see get_capabilities)."""
    from dataclasses import asdict
    on = {k for k, v in asdict(_make_client().get_capabilities()).items() if v}
    assert on == {"camera", "pause_resume", "chamber_light", "bed_levelling", "timelapse", "file_upload", "fan_control",
                  "temp_control", "direct_upload", "file_browser", "file_delete", "recordings"}


def test_flags_that_have_no_implementation_stay_off():
    caps = _make_client().get_capabilities()
    assert not (caps.file_models or caps.file_history or caps.file_download or caps.axis_jog or caps.home_axes
                or caps.nozzle_temp or caps.chamber_temp or caps.gcode or caps.skip_objects)


@pytest.mark.parametrize("pi_status,norm", [(1, "RUNNING"), (20, "RUNNING"), (5, "RUNNING"), (13, "RUNNING"), (6, "PAUSE"),
                                            (8, "FAILED"), (14, "FAILED"), (9, "FINISH"), (0, "IDLE")])
def test_every_known_sub_state_normalises(pi_status, norm):
    client = _make_client()
    client._on_ws_message(None, json.dumps(_status_msg({"CurrentStatus": [0], "PrintInfo": {"Status": pi_status}})))
    assert client.state.state == norm


def test_an_unknown_sub_state_during_a_print_reads_as_printing_not_idle():
    from app.plugins.elegoo_centauri.client import derive_print_state
    assert derive_print_state([0], 99, "printing") == "printing"       # mid-print, code Themis doesn't know
    assert derive_print_state([1], 99, None) == "printing"             # CurrentStatus says printing
    assert derive_print_state([0], 99, "standby") == "standby"         # unknown while idle stays idle
    assert derive_print_state([0], 99, None) == "standby"


def test_current_status_8_only_counts_when_print_info_says_nothing():
    from app.plugins.elegoo_centauri.client import derive_print_state
    assert derive_print_state([8], None, None) == "complete"
    assert derive_print_state([8], 13, None) == "printing"             # PrintInfo.Status wins
    assert derive_print_state([0], 9, "printing") == "complete"        # the real FINISH frame


def test_a_cancel_is_latched_until_a_new_print_starts():
    from app.plugins.elegoo_centauri.client import derive_print_state
    assert derive_print_state([0], 0, "cancelled") == "cancelled"
    assert derive_print_state([0], 1, "cancelled") == "warming_up"
    assert derive_print_state([0], 0, None) == "standby"               # a new session does not inherit it
    assert derive_print_state([1], 0, "cancelled") == "printing"       # a new print starting releases it
    assert derive_print_state([1], 0, "standby") == "printing"         # ...and is never idle (reconcile would close the job)


def test_serializer_exposes_the_light_and_identity_keys():
    from app.plugins.elegoo_centauri.client import serialize_elegoo
    s = ElegooState(connected=True, chamber_light=True, firmware_version="V1.1.29", machine_name="Centauri Carbon",
                    task_id="t-1", error_number=3)
    out = serialize_elegoo(s, 7)
    assert {k: out[k] for k in ("chamber_light", "firmware_version", "machine_name", "task_id", "error_number")} == {
        "chamber_light": True, "firmware_version": "V1.1.29", "machine_name": "Centauri Carbon", "task_id": "t-1", "error_number": 3}


@pytest.mark.parametrize("message", [
    {"Topic": "sdcp/attributes/X", "Attributes": {"MainboardID": "MB1", "FirmwareVersion": "V1.1.29", "MachineName": "Centauri Carbon"}},
    {"Topic": "sdcp/attributes/X", "Data": {"Data": {"MainboardID": "MB1", "FirmwareVersion": "V1.1.29", "MachineName": "Centauri Carbon"}}},
])
def test_attributes_are_read_top_level_or_nested(message):
    client = _make_client()
    client._on_ws_message(None, json.dumps(message))
    assert (client.state.mainboard_id, client.state.firmware_version, client.state.machine_name) == ("MB1", "V1.1.29", "Centauri Carbon")


def test_attributes_survive_the_next_status_frame():
    client = _make_client()
    client._on_ws_message(None, json.dumps({"Topic": "sdcp/attributes/X", "Attributes": {"FirmwareVersion": "V1.1.29"}}))
    client._on_ws_message(None, json.dumps(_status_msg({"CurrentStatus": [0], "PrintInfo": {"Status": 0}})))
    assert client.state.firmware_version == "V1.1.29"


def test_no_placeholder_filament_is_reported():
    assert _make_client().get_loaded_filaments() == []                 # the ABC default: topology carries the spool
