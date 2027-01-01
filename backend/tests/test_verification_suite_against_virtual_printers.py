"""The manual real-protocol checks (backend/protocol_verification) must themselves be correct, and our virtual
printers must agree with them. So run those very checks against the virtual printers: if a virtual printer drifts
from what the verification asserts about real hardware, this fails in CI long before anyone plugs in a printer.
"""
import asyncio
import importlib
import inspect

import httpx


from tests.virtual_printers import fake_bambu_ftps as bambu_fake
from tests.virtual_printers import fake_moonraker as moon_fake

SACRIFICIAL = "themis-verify-1.gcode"


def _run_all(module_name: str, **fixtures) -> list[str]:
    """Call every `test_*` in a verification module with the given fixture values; returns the names run."""
    mod = importlib.import_module(module_name)
    ran = []
    for name, fn in sorted(vars(mod).items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        params = inspect.signature(fn).parameters
        try:
            fn(**{p: fixtures[p] for p in params})
        except KeyError as e:
            raise AssertionError(f"{module_name}.{name} needs an unknown fixture {e}") from e
        ran.append(name)
    return ran


def test_bambu_verification_checks_pass_against_the_virtual_printer(monkeypatch):
    storage = bambu_fake.VirtualBambuStorage({
        "Benchy.gcode.3mf": b"PK\x05\x06" + b"\x00" * 18,                    # an (empty) zip: is_zipfile → True
        "cache/Cached.gcode.3mf": b"PK\x05\x06" + b"\x00" * 18,
    })
    bambu_fake.install(monkeypatch, storage)

    ran = _run_all("protocol_verification.test_bambu_files",
                   client=bambu_fake.make_client(), require_write=None, sacrificial_name=SACRIFICIAL)

    assert len(ran) == 6 and not storage.files.keys() & {SACRIFICIAL}         # the write round trip cleaned up after itself


def test_bambu_slot_write_check_passes_against_the_virtual_printer_and_puts_the_slot_back(monkeypatch):
    from app.plugins.bambu.client import BambuMQTTClient
    from protocol_verification import test_bambu_ams
    from tests.virtual_printers.fake_bambu_mqtt import VirtualBambuBroker, ams_report, install

    broker = VirtualBambuBroker(report=ams_report())
    install(monkeypatch, broker)
    client = BambuMQTTClient("127.0.0.1", "01P00A000000000", "12345678")
    client.connect()
    try:
        test_bambu_ams._until(lambda: client.connected and client._topology_report.get("ams"), "no report", 5)
        ran = _run_all("protocol_verification.test_bambu_ams", live_trays=ams_report(), slot_printer=client)
    finally:
        client.disconnect()
        broker.close()
    assert len(ran) == 4
    assert broker.report == ams_report()


def test_bambu_camera_check_passes_against_the_virtual_camera(monkeypatch):
    import asyncio
    import threading

    from tests.virtual_printers import fake_bambu_camera

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)      # the check runs its own loop, so the camera needs another
    thread.start()

    async def start():
        return await fake_bambu_camera.VirtualBambuCamera([b"\xff\xd8" + n + b"\xff\xd9" for n in (b"0", b"1", b"2")]).__aenter__()

    printer = asyncio.run_coroutine_threadsafe(start(), loop).result(5)
    try:
        fake_bambu_camera.install(monkeypatch, printer)
        ran = _run_all("protocol_verification.test_bambu_camera",
                       jpeg_port_cfg={"host": "127.0.0.1", "access_code": fake_bambu_camera.ACCESS_CODE})
    finally:
        asyncio.run_coroutine_threadsafe(printer.stop(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()
    assert ran == ["test_the_camera_port_sends_whole_live_jpegs"]


def test_moonraker_verification_checks_pass_against_the_virtual_printer(monkeypatch):
    server = moon_fake.VirtualMoonraker({
        "part.gcode": {"data": b"G28\n", "modified": 1_759_000_000.0,
                       "meta": {"estimated_time": 3600, "filament_total": 1200.5, "filament_weight_total": 3.5,
                                "slicer": "OrcaSlicer"}},
        "sub/inner.gcode": {"data": b"G0\n", "modified": 1_759_000_200.0},
    })
    moon_fake.install(monkeypatch, server)

    ran = _run_all("protocol_verification.test_moonraker_files",
                   client=moon_fake.make_client(), require_write=None, sacrificial_name=SACRIFICIAL)

    assert len(ran) == 6 and SACRIFICIAL not in server.files


def test_moonraker_recording_checks_pass_against_the_virtual_printer(monkeypatch):
    server = moon_fake.VirtualMoonraker()
    server.timelapse = {
        "timelapse_part_20261201_0930.mp4": {"data": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, "modified": 1_764_581_400.0},
        "timelapse_part_20261201_0930.jpg": {"data": b"\xff\xd8", "modified": 1_764_581_400.0},
    }
    moon_fake.install(monkeypatch, server)

    ran = _run_all("protocol_verification.test_moonraker_recordings", client=moon_fake.make_client())

    assert len(ran) == 3


def test_elegoo_recording_checks_pass_against_the_virtual_printer(monkeypatch):
    from tests.virtual_printers import fake_sdcp
    printer = fake_sdcp.VirtualSdcp()
    printer.history = [fake_sdcp.task("a1b2c3", "Cube.gcode", video="/local/aic_tlp/Cube.mp4", thumb="/local/aic_tlp/Cube.png")]
    printer.http_files = {"/local/aic_tlp/Cube.mp4": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64,
                          "/local/aic_tlp/Cube.png": b"\x89PNG\r\n"}

    ran = _run_all("protocol_verification.test_elegoo_recordings", client=fake_sdcp.install(monkeypatch, printer))

    assert len(ran) == 4


def test_elegoo_file_checks_pass_against_the_virtual_printer(monkeypatch):
    from tests.virtual_printers import fake_sdcp
    printer = fake_sdcp.VirtualSdcp()
    printer.files = {"/local/Benchy.gcode": {"data": b"G28\n" * 100, "CreateTime": 1_790_852_301, "TotalLayers": 794},
                     "/local/parts/inner.gcode": {"data": b"G0\n"}}
    client = fake_sdcp.install(monkeypatch, printer)

    ran = _run_all("protocol_verification.test_elegoo_files", client=client, require_write=None, sacrificial_name=SACRIFICIAL)

    assert len(ran) == 5 and set(printer.files) == {"/local/Benchy.gcode", "/local/parts/inner.gcode"}



def _run_skip_aware(module_name: str, skip: frozenset[str] = frozenset(), **fixtures) -> tuple[list[str], list[str]]:
    """Like `_run_all`, but a check that calls pytest.skip (or is named in `skip`) counts as skipped: returns (ran, skipped)."""
    import pytest
    mod = importlib.import_module(module_name)
    ran, skipped = [], []
    for name, fn in sorted(vars(mod).items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        if name in skip:
            skipped.append(name)
            continue
        try:
            fn(**{p: fixtures[p] for p in inspect.signature(fn).parameters})
        except KeyError as e:
            raise AssertionError(f"{module_name}.{name} needs an unknown fixture {e}") from e
        except pytest.skip.Exception:
            skipped.append(name)
            continue
        ran.append(name)
    return ran, skipped


SLOW_ONLY = frozenset({"test_c40_an_idle_link_stays_open_and_status_cadence"})   # only waits 130 s; nothing to fake


def test_elegoo_contract_suite_passes_against_the_virtual_printer(monkeypatch):
    """The whole SDCP contract suite, every tier, over a real WebSocket against the virtual printer (prints move on by
    themselves; every wait is scaled down). If the virtual printer and the suite disagree, one of them is wrong."""
    from app.plugins.elegoo_centauri.client import ElegooCentauriClient
    from protocol_verification.sdcp_probe import SdcpProbe
    from tests.virtual_printers import fake_sdcp
    from tests.waiting import wait_until

    printer = fake_sdcp.VirtualSdcp(ip="127.0.0.1")
    printer.autoplay_tick = 0.01
    printer.leveling_ticks, printer.print_ticks, printer.cancel_ticks = 100, 200, 5      # 1 s, 2 s, 0.05 s
    monkeypatch.setattr(httpx, "post", printer.http_post)
    monkeypatch.setattr(httpx, "stream", printer.http_stream)
    monkeypatch.delenv("THEMIS_VERIFY_ELEGOO_PRINT_FILE", raising=False)
    with printer.serve() as port:
        printer.port = port
        probe = SdcpProbe("127.0.0.1", port, scale=0.02).connect()
        probe.request(1, {})
        client = ElegooCentauriClient(ip_address="127.0.0.1", port=port)
        client.connect()
        try:
            asyncio.run(wait_until(lambda: client.connected and bool(client.state.mainboard_id), timeout=10,
                                   what="the client connected"))
            ran, skipped = _run_skip_aware(
                "protocol_verification.test_elegoo_contract", skip=SLOW_ONLY, probe=probe, elegoo_client=client,
                require_write=None, require_motion=None, require_print=None, require_slow=None)
            asyncio.run(wait_until(lambda: printer.print_status == fake_sdcp.IDLE, timeout=5,
                                   what="the last cancelled print dropped back to standby"))
        finally:
            client.disconnect()
            probe.close()

    assert skipped == sorted(SLOW_ONLY), f"skipped against the virtual printer: {skipped}"
    assert len(ran) == 25
    assert {"test_c30_a_print_runs_to_completion", "test_c31_pause_resume_stop_and_busy",
            "test_c32_a_stop_during_bed_calibration_is_acked_and_deferred"} <= set(ran)
    assert not [p for p in printer.files if "themis-contract" in p], "the suite left files on the printer"
    assert printer.print_status == fake_sdcp.IDLE and not printer.deferred_stop
    # everything the suite changed, it put back
    assert printer.fans == {"ModelFan": 0, "AuxiliaryFan": 0, "BoxFan": 0}
    assert (printer.second_light, printer.rgb) == (0, [255, 255, 255])
    assert all(printer.temps[k] == 0 for k in ("TempTargetHotbed", "TempTargetNozzle", "TempTargetBox"))
    assert not printer.video_enabled


U1_SLOW_ONLY = frozenset({"test_u50_an_idle_link_stays_open_past_the_stale_timeout"})   # only waits 90 s; nothing to fake


def test_u1_contract_suite_passes_against_the_virtual_printer(monkeypatch):
    """The whole Snapmaker U1 Moonraker contract suite, every tier, against the virtual U1: the WebSocket over a real socket,
    HTTP through the patched httpx. Prints move on by themselves; every wait is scaled down."""
    from app.plugins.snapmaker.client import SnapmakerExtendedClient
    from protocol_verification.moonraker_probe import MoonrakerProbe
    from protocol_verification.test_u1_contract import _client_objects
    from tests.waiting import wait_until

    server = moon_fake.VirtualMoonraker(objects=moon_fake.u1_objects(), api_key="u1-key", ip="127.0.0.1")
    server.webcams = [{"name": "cam", "service": "webrtc-camerastreamer", "enabled": True,      # what a U1 advertises
                       "stream_url": "/webcam/webrtc", "snapshot_url": "/webcam/snapshot.jpg"}]
    server.autoplay_tick, server.print_ticks = 0.01, 400                                       # a print takes 4 s
    moon_fake.install(monkeypatch, server)
    with server.serve() as port:
        probe = MoonrakerProbe(f"http://127.0.0.1:{port}", "u1-key", scale=0.02).connect()
        probe.subscribe(_client_objects(list(server.objects)))
        client = SnapmakerExtendedClient(ip_address="127.0.0.1", port=port, api_key="u1-key")
        client.connect()
        try:
            asyncio.run(wait_until(lambda: client.connected and bool(client.state.trays) and bool(client.state.model), timeout=10,
                                   what="the client connected"))
            ran, skipped = _run_skip_aware(
                "protocol_verification.test_u1_contract", skip=U1_SLOW_ONLY, probe=probe, u1_client=client,
                require_write=None, require_motion=None, require_print=None, require_slow=None)
        finally:
            client.disconnect()
            probe.close()

    assert skipped == sorted(U1_SLOW_ONLY), f"skipped against the virtual printer: {skipped}"
    assert len(ran) == 25
    assert {"test_u40_a_print_runs_to_completion", "test_u41_pause_resume_cancel_and_a_second_start_is_refused",
            "test_u34_tool_n_selects_extruder_n", "test_u31_a_jog_is_relative_and_a_refused_jog_leaves_absolute_mode"} <= set(ran)
    assert not [p for p in server.files if "themis-contract" in p], "the suite left files on the printer"
    assert server.started[-2:] and all(n.startswith("themis-contract-") for n in server.started)
    # everything the suite changed, it put back
    o = server.objects
    assert o["heater_bed"]["target"] == 0.0 and all(o[n]["target"] == 0.0 for n in ("extruder", "extruder1", "extruder2", "extruder3"))
    assert o["toolhead"]["extruder"] == "extruder" and o["gcode_move"]["absolute_coordinates"] is True
    assert o["print_stats"]["state"] == "cancelled"
    # except U-41's cancel, which leaves a U1 un-homed with the bed at Z=200, as the live U1 does
    assert o["toolhead"]["homed_axes"] == "" and o["toolhead"]["position"][2] == 200.0 and o["pause_resume"]["is_paused"] is False
    assert server.rejected_handshakes == 1                                                   # U-02's wrong key, nothing else
    assert server.unknown_gcode == ["THEMIS_CONTRACT_NO_SUCH_COMMAND"]                       # U-22, and nothing the client sent


def test_discovery_verification_checks_pass_against_the_virtual_lan(monkeypatch):
    from tests.virtual_printers.virtual_network import VirtualNetwork
    lan = VirtualNetwork()
    lan.add_bambu("192.168.7.20")
    lan.add_elegoo("192.168.7.40")
    lan.add_moonraker("192.168.7.30")
    from tests.virtual_printers.virtual_network import bambu_ssdp_reply
    lan.announcements = [("192.168.7.20", bambu_ssdp_reply("192.168.7.20", "01P00A000000001", "C12", "3DP"))]
    monkeypatch.setenv("THEMIS_VERIFY_BAMBU_HOST", "192.168.7.20")
    monkeypatch.setenv("THEMIS_VERIFY_ELEGOO_HOST", "192.168.7.40")
    monkeypatch.setenv("THEMIS_VERIFY_MOONRAKER_URL", "http://192.168.7.30:7125")

    ran = _run_all("protocol_verification.test_discovery", net=lan,
                   bambu_cfg={"host": "192.168.7.20"}, elegoo_cfg={"host": "192.168.7.40"},
                   moonraker_cfg={"url": "http://192.168.7.30:7125"}, discovery_cfg={"range": "192.168.7.0/24"})

    assert len(ran) == 9


def test_alarm_verification_checks_pass_against_virtual_error_reports(monkeypatch):
    from app.plugins.bambu.client import BambuMQTTClient
    from app.plugins.elegoo_centauri.client import ElegooCentauriClient
    from app.plugins.snapmaker.client import SnapmakerExtendedClient
    from tests.virtual_printers.alarm_payloads import bambu_report, elegoo_status, moonraker_status

    bambu = BambuMQTTClient(ip_address="192.0.2.7", serial_number="S", access_code="1")
    bambu._handle_message(bambu_report([(0x07000100, 0x00020001)]))
    seen = [bambu_report([(0x07000100, 0x00020001)])]

    elegoo = ElegooCentauriClient(ip_address="192.0.2.5")
    elegoo._parse_status_msg(elegoo_status(error_number=0))        # raw = the whole message, as a live push leaves it

    moon = SnapmakerExtendedClient(ip_address="192.0.2.6")
    status = moonraker_status({"state": "ready", "state_message": "ok"}, {"state": "standby", "message": ""})["params"][0]
    moon._apply_status(status)

    import httpx
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(
        200, json={"result": {"status": status}}, request=httpx.Request("GET", url)))

    ran = _run_all("protocol_verification.test_alarms", bambu_report=(bambu, seen), elegoo_client=elegoo,
                   moonraker_cfg={"url": "http://192.0.2.6:7125", "api_key": None})

    assert len(ran) == 5


def test_spoolman_weight_verification_checks_pass_against_the_mock_spoolman():
    """The mock encodes the PATCH remaining_weight semantics the deduction model relies on (BIZ-203)."""
    import copy
    from types import SimpleNamespace
    from starlette.testclient import TestClient
    from tests import spoolman_mock

    saved = (copy.deepcopy(spoolman_mock._FILAMENTS), copy.deepcopy(spoolman_mock._SPOOLS))
    try:
        with TestClient(spoolman_mock.app) as http:
            ran = _run_all("protocol_verification.test_spoolman_weight",
                           spoolman=SimpleNamespace(http=http, spool_id=1), require_write=None)
        assert len(ran) == 4
        assert [s["remaining_weight"] for s in spoolman_mock._SPOOLS] == [800.0, 500.0]      # the checks restored the spool
    finally:
        spoolman_mock._FILAMENTS[:] = saved[0]
        spoolman_mock._SPOOLS[:] = saved[1]


def test_spoolman_tag_verification_checks_pass_against_the_mock_spoolman():
    """The mock encodes the custom-field semantics NFC tag links rely on (BIZ-448)."""
    from types import SimpleNamespace
    from starlette.testclient import TestClient
    from app.plugins.spoolman import tags
    from tests import spoolman_mock

    with TestClient(spoolman_mock.app) as http:
        assert http.post(f"/api/v1/field/spool/{tags.FIELD}", json=tags.FIELD_DEFINITION).status_code == 200
        spoolman_mock._SPOOLS[0]["extra"] = {tags.FIELD: tags.encode_uids(["AABBCCDD"])}
        ran = _run_all("protocol_verification.test_spoolman_tags", spoolman=SimpleNamespace(http=http, spool_id=1), require_write=None)
    assert len(ran) == 3
    assert spoolman_mock._SPOOLS[0]["extra"] == {tags.FIELD: tags.encode_uids(["AABBCCDD"])}      # the checks restored the spool


def test_the_suite_skips_cleanly_without_a_printer_configured():
    """Collected by hand (not by default), every check must skip — never error — when no printer is configured."""
    import subprocess
    import sys
    from pathlib import Path
    env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("THEMIS_VERIFY_")}
    out = subprocess.run([sys.executable, "-m", "pytest", "protocol_verification", "-q", "-p", "no:cacheprovider"],
                         cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "skipped" in out.stdout and "failed" not in out.stdout and "error" not in out.stdout.lower()


def test_the_normal_gates_never_collect_the_real_protocol_suite():
    import tomllib
    from pathlib import Path
    cfg = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())
    assert cfg["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def test_topology_verification_against_virtual_moonraker(monkeypatch):
    from app.plugins.snapmaker.client import SnapmakerExtendedClient
    from tests.virtual_printers import fake_moonraker as fm
    from protocol_verification.test_moonraker_status import test_live_topology_reports_configured_tools_and_positions
    server = fm.VirtualMoonraker(api_key='topology-key')
    server.objects = {'configfile': {'settings': {'extruder': {'nozzle_diameter': .4},
        'extruder1': {'nozzle_diameter': .6}, 'extruder2': {'nozzle_diameter': .4}, 'extruder3': {'nozzle_diameter': .4}}},
        'print_task_config': {'filament_exist': [True, False, True, False], 'filament_type': ['PLA', '', 'PLA', ''],
        'filament_vendor': ['Generic'] * 4, 'filament_sub_type': ['Silk'] * 4, 'filament_color_rgba': ['FF0000FF'] * 4}}
    fm.install(monkeypatch, server)
    c = SnapmakerExtendedClient('192.0.2.20', api_key='topology-key')
    test_live_topology_reports_configured_tools_and_positions(c)
    topology = c.refresh_topology({})
    assert [t.nozzle_mm for t in topology.tools] == [.4, .6, .4, .4]
    assert [p.filament is None for p in topology.positions] == [False, True, False, True]
    assert all(method == 'GET' for method, _ in server.requests)


def test_moonraker_exclude_object_checks_pass_against_the_virtual_printer(monkeypatch):
    server = moon_fake.VirtualMoonraker()
    server.exclude_objects = ["BRACKET.STL_ID_0_COPY_0", "CLIP_ID_1_COPY_0"]
    server.excluded_objects = ["CLIP_ID_1_COPY_0"]
    server.objects = {"exclude_object": server.exclude_object_status()}     # what /printer/objects/query answers
    moon_fake.install(monkeypatch, server)

    ran = _run_all("protocol_verification.test_moonraker_exclude_object", client=moon_fake.make_client())

    assert len(ran) == 3


def test_moonraker_mmu_checks_pass_against_the_virtual_printer(monkeypatch):
    from app.plugins.moonraker.client import MoonrakerClient
    server = moon_fake.VirtualMoonraker()
    server.objects = {"mmu": moon_fake.happy_hare_mmu(
        [{"material": "PLA", "vendor": "Acme", "color": "ff0000"}, None, {"material": "PETG", "color": "teal"}], ttg_map=[2, 0, 1, -1])}
    moon_fake.install(monkeypatch, server)

    ran = _run_all("protocol_verification.test_moonraker_mmu", client=MoonrakerClient("192.0.2.31"))

    assert len(ran) == 4


def test_moonraker_status_checks_pass_against_the_virtual_u1(monkeypatch):
    """BIZ-433: every status/camera/tool-data assumption `test_moonraker_status` makes about a real U1 holds on the virtual one."""
    server = moon_fake.VirtualMoonraker(objects=moon_fake.u1_objects(), api_key="u1-key")
    server.webcams = [{"name": "cam", "stream_url": "/webcam/?action=stream", "snapshot_url": "/webcam/?action=snapshot"}]
    moon_fake.install(monkeypatch, server)

    ran = _run_all("protocol_verification.test_moonraker_status", client=moon_fake.make_client(api_key="u1-key"))

    assert len(ran) == 13
    assert ("GET", "/webcam/stream.mjpg") in server.requests
