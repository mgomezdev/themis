"""Moonraker/Klipper status + camera assumptions behind `SnapmakerExtendedClient` (read-only GETs)."""
import time

import httpx
import pytest

from app.plugins.snapmaker.client import SnapmakerExtendedClient


@pytest.fixture
def client(moonraker_cfg) -> SnapmakerExtendedClient:
    from urllib.parse import urlparse
    u = urlparse(moonraker_cfg["url"])
    return SnapmakerExtendedClient(ip_address=u.hostname, port=u.port or 7125, api_key=moonraker_cfg["api_key"])


def _status(client, *objects):
    r = httpx.get(f"{client._http_base}/printer/objects/query", params={o: "" for o in objects},
                  headers=client._headers(), timeout=15)
    r.raise_for_status()
    return r.json()["result"]["status"]


def test_display_status_progress_is_a_zero_to_one_fraction(client):
    """The serializer multiplies by 100; a percent here would show 100x too large."""
    p = _status(client, "display_status")["display_status"]["progress"]
    print("display_status.progress:", p)
    assert 0.0 <= p <= 1.0


def test_status_objects_the_client_reads_exist_with_the_expected_keys(client):
    s = _status(client, "print_stats", "heater_bed", "extruder", "toolhead", "webhooks")
    print({k: sorted(v) for k, v in s.items()})
    assert {"state", "filename", "print_duration"} <= set(s["print_stats"])
    assert {"temperature", "target"} <= set(s["heater_bed"]) and {"temperature", "target"} <= set(s["extruder"])
    assert isinstance(s["toolhead"]["extruder"], str)            # "extruder2" etc. maps to the active tool index
    assert {"state", "state_message"} <= set(s["webhooks"])


def test_camera_mjpeg_url_serves_an_mjpeg_stream(client):
    url = client.camera_mjpeg_url
    with httpx.stream("GET", url, timeout=10) as r:
        print(url, r.status_code, r.headers.get("content-type"))
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("multipart/x-mixed-replace")


def test_print_task_config_describes_each_tool_s_filament(client):
    """Source of the U1's loaded_filaments: four parallel per-tool lists, `filament_color_rgba` as RRGGBBAA."""
    cfg = _status(client, "print_task_config")["print_task_config"]
    print({k: cfg.get(k) for k in ("filament_exist", "filament_type", "filament_vendor", "filament_color_rgba")})
    for key in ("filament_exist", "filament_type", "filament_vendor", "filament_sub_type", "filament_color_rgba"):
        assert isinstance(cfg[key], list) and len(cfg[key]) == 4, key
    assert all(len(c) == 8 for c in cfg["filament_color_rgba"])
    from app.plugins.snapmaker.client import _trays_from_task_config
    trays = _trays_from_task_config(cfg)
    assert [t["slot"] for t in trays] == [0, 1, 2, 3]


def test_print_task_config_carries_the_per_print_preferences(client):
    """What `SET_PRINT_PREFERENCES` / `SET_PRINT_USED_EXTRUDERS` change before a start (read-only; that a print honours them
    needs a sacrificial print: watch the calibration run)."""
    cfg = _status(client, "print_task_config")["print_task_config"]
    print({k: cfg.get(k) for k in ("auto_bed_leveling", "flow_calibrate", "flow_calib_extruders", "extruders_used")})
    assert isinstance(cfg["auto_bed_leveling"], bool) and isinstance(cfg["flow_calibrate"], bool)
    assert isinstance(cfg["extruders_used"], list) and len(cfg["extruders_used"]) == 4


def test_live_topology_reports_configured_tools_and_positions(client):
    """Read current nozzle configuration and U1 slot contents without opening/replacing its printer session."""
    before = client._ws
    first = client.refresh_topology({})
    second = client.refresh_topology({})
    assert client._ws is before
    assert len(first.positions) >= len(first.tools) > 0
    assert all(tool.nozzle_mm > 0 for tool in first.tools)
    assert [p.id for p in first.positions] == [p.id for p in second.positions]
    print('configured tool sizes:', [(t.id, t.nozzle_mm) for t in second.tools])
    print('configured positions:', len(second.positions), 'loaded:', sum(p.filament is not None for p in second.positions))


# --- BIZ-435..439: assumptions the U1 backlog encodes in the virtual printer -----------------------------------------------------

def _get(client, route, **params):
    r = httpx.get(f"{client._http_base}{route}", params=params, headers=client._headers(), timeout=15)
    r.raise_for_status()
    return r.json()["result"]


def test_print_stats_carries_the_measured_length_and_total_time(client):
    """BIZ-436: `print_usage` = `filament_used` (mm, all tools together) + `total_duration` (s). Whether a tool change on the U1
    skews `filament_used` needs a real multi-tool print: compare it with the slicer's total after one.
    The real print time assumes `print_duration` leaves out the warm-up and pauses, `total_duration` neither (run this during a
    pause too: that half only checks then)."""
    ps = _status(client, "print_stats")["print_stats"]
    print({k: ps.get(k) for k in ("state", "filename", "filament_used", "total_duration", "print_duration")})
    assert isinstance(ps["filament_used"], (int, float)) and ps["filament_used"] >= 0
    assert isinstance(ps["total_duration"], (int, float)) and ps["total_duration"] >= 0
    assert ps["print_duration"] <= ps["total_duration"]
    if ps["state"] == "paused":
        time.sleep(3)
        later = _status(client, "print_stats")["print_stats"]
        assert later["total_duration"] > ps["total_duration"]
        assert later["print_duration"] == pytest.approx(ps["print_duration"], abs=1)


def test_motion_objects_report_speed_factor_and_homed_axes(client):
    """BIZ-438: the console reads `gcode_move.speed_factor` (1.0 = 100 %) and `toolhead.homed_axes` ("xyz" letters)."""
    s = _status(client, "gcode_move", "toolhead")
    print("speed_factor:", s["gcode_move"].get("speed_factor"), "homed_axes:", repr(s["toolhead"].get("homed_axes")))
    assert isinstance(s["gcode_move"]["speed_factor"], (int, float)) and s["gcode_move"]["speed_factor"] > 0
    assert isinstance(s["toolhead"]["homed_axes"], str) and set(s["toolhead"]["homed_axes"].lower()) <= set("xyz")


def test_the_u1_is_fingerprinted_and_identifies_itself(client):
    """BIZ-437: discovery offers the host to the U1 plugin by `is_u1`; identity comes from `printer.info` and `machine.system_info`."""
    from app.plugins.snapmaker.client import is_u1
    system_info = _get(client, "/machine/system_info").get("system_info") or {}
    objects = _get(client, "/printer/objects/list").get("objects") or []
    info = _get(client, "/printer/info")
    print("product_info:", system_info.get("product_info"), "hostname:", info.get("hostname"), "version:", info.get("software_version"))
    assert is_u1(system_info, objects)
    assert info.get("hostname") and info.get("software_version")


def test_every_tool_is_selectable(client):
    """BIZ-438: `tool_select` needs >1 extruder and a `T<n>` per tool: a `gcode_macro t<n>` in the configfile (Klipper lower-cases
    section names), or native commands on a U1, whose config only has macros for the extended slots past its extruders."""
    settings = _status(client, "configfile")["configfile"]["settings"]
    extruders = sorted(k for k in settings if k == "extruder" or (k.startswith("extruder") and k[8:].isdigit()))
    macros = sorted(k for k in settings if k.startswith("gcode_macro t") and k[13:].isdigit())
    print("extruders:", extruders, "tool macros:", macros)
    physical = {f"gcode_macro t{i}" for i in range(len(extruders))}
    is_u1 = "print_task_config" in _get(client, "/printer/objects/list")["objects"]
    assert len(extruders) > 1 and (not physical & set(macros) if is_u1 else physical <= set(macros))


def test_filament_sensors_report_detected_and_enabled_flags(client):
    """BIZ-439: runout alarms read `filament_detected` + `enabled` (both bool) from every `filament_*_sensor` object."""
    sensors = [o for o in _get(client, "/printer/objects/list")["objects"]
               if o.startswith(("filament_switch_sensor ", "filament_motion_sensor "))]
    print("sensors:", sensors)
    if not sensors:
        pytest.skip("no filament sensors configured")
    status = _status(client, *sensors)
    for name in sensors:
        assert isinstance(status[name]["filament_detected"], bool) and isinstance(status[name]["enabled"], bool), name


def test_webcams_advertise_stream_and_snapshot_urls(client):
    """BIZ-439: the snapshot comes from the webcam's `snapshot_url` (absolute, or relative to the printer's host)."""
    cams = _get(client, "/server/webcams/list").get("webcams") or []
    print("webcams:", [(c.get("name"), c.get("stream_url"), c.get("snapshot_url")) for c in cams])
    if not cams:
        pytest.skip("no webcam configured in Moonraker; the U1 fallback URL is checked by test_camera_mjpeg_url_serves_an_mjpeg_stream")
    assert all(isinstance(c.get("stream_url"), str) and isinstance(c.get("snapshot_url"), str) for c in cams)


def test_gcodes_directory_reports_disk_usage(client):
    """BIZ-439: `storage_info` reads `disk_usage` {total, used, free} (bytes) from the gcodes directory listing."""
    usage = _get(client, "/server/files/directory", path="gcodes")["disk_usage"]
    print("disk_usage:", usage)
    assert all(isinstance(usage[k], int) and usage[k] >= 0 for k in ("total", "used", "free"))
