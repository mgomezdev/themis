"""The Snapmaker U1 backlog (BIZ-329: BIZ-435/437/438/439/436) driven through the virtual Moonraker (BIZ-433): the real clients talk
JSON-RPC to the Klipper object model in process (`fm.connect`) or over a real socket (`server.serve`)."""
import asyncio
import json
import logging

import httpx
import pytest

from app.plugins.moonraker.client import MoonrakerClient
from app.plugins.snapmaker.client import SnapmakerExtendedClient, is_u1
from app.plugins._protocols.moonraker import client as transport
from app.services import printer_setup
from tests.virtual_printers import fake_moonraker as fm
from tests.waiting import wait_until


def u1(monkeypatch, **objects_kw) -> tuple[fm.VirtualMoonraker, SnapmakerExtendedClient]:
    server = fm.VirtualMoonraker(objects=fm.u1_objects(**objects_kw))
    fm.install(monkeypatch, server)
    client = fm.connect(server, SnapmakerExtendedClient(ip_address=server.ip))
    return server, client


def generic(monkeypatch, objects: dict, **kw) -> tuple[fm.VirtualMoonraker, MoonrakerClient]:
    server = fm.VirtualMoonraker(objects=objects, **{k: v for k, v in kw.items() if k == "files"})
    fm.install(monkeypatch, server)
    client = fm.connect(server, MoonrakerClient(ip_address=server.ip, toolheads=kw.get("toolheads", 1)))
    return server, client


def plain_objects(**extra) -> dict:
    objs = {k: v for k, v in fm.u1_objects(tools=1, sensors=()).items() if k != "print_task_config"}
    objs["configfile"] = {"settings": {"extruder": {"nozzle_diameter": 0.4}}}
    objs.update(extra)
    return objs


class Recorder:
    def __init__(self) -> None:
        self.states: list = []
        self.completions: list = []

    async def state(self, s) -> None:
        self.states.append(s)

    async def complete(self, s) -> None:
        self.completions.append(s)


async def wired(monkeypatch, **objects_kw):
    rec = Recorder()
    server = fm.VirtualMoonraker(objects=fm.u1_objects(**objects_kw))
    fm.install(monkeypatch, server)
    c = SnapmakerExtendedClient(ip_address=server.ip, on_state_change=rec.state, on_print_complete=rec.complete)
    c._loop = asyncio.get_running_loop()
    return server, c, rec


async def drain() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


# --- BIZ-433: the virtual U1 drives the real client ------------------------------------------------------------------------

def test_the_u1_session_reads_four_tools_their_filament_and_klippy_ready(monkeypatch):
    server, c = u1(monkeypatch)
    assert c.connected is True
    assert len(c.state.extruder_temps) == 4
    assert [t["type"] for t in c.get_loaded_filaments()] == ["PLA", "PETG", "", "PLA"]
    assert {"print_stats", "extruder3", "print_task_config", "gcode_move"} <= server.subscribed
    server.update(extruder2={"temperature": 199.5, "target": 200.0})
    assert c.state.temperatures["extruders"][2] == {"index": 2, "temp": 199.5, "target": 200.0}


def test_the_client_opens_a_real_socket_and_sees_the_print_timeline(monkeypatch):
    server = fm.VirtualMoonraker(objects=fm.u1_objects())
    fm.install(monkeypatch, server)
    with server.serve() as port:
        c = SnapmakerExtendedClient(ip_address="127.0.0.1", port=port)
        c.connect()
        try:
            asyncio.run(wait_until(lambda: c.connected, what="klippy ready over the socket"))
            server.start_print("cube.gcode", filament_used=10.0)
            asyncio.run(wait_until(lambda: c.is_printing, what="printing"))
            server.finish_print()
            asyncio.run(wait_until(lambda: c.state.print_state == "complete", what="complete"))
        finally:
            c.disconnect()
    assert c.connected is False


# --- BIZ-435: transport events ---------------------------------------------------------------------------------------------

async def test_connecting_to_a_printer_resting_in_complete_fires_no_completion(monkeypatch):
    server, c, rec = await wired(monkeypatch)
    server.objects["print_stats"]["state"] = "complete"
    fm.connect(server, c)
    await drain()
    assert rec.completions == []
    server.start_print("next.gcode")
    server.finish_print()
    await drain()
    assert len(rec.completions) == 1                          # a print seen through to the end still completes, once


async def test_a_reconnect_resets_the_seed_so_a_completion_during_the_gap_is_not_replayed(monkeypatch):
    server, c, rec = await wired(monkeypatch)
    fm.connect(server, c)
    server.start_print("a.gcode")
    server.objects["print_stats"]["state"] = "complete"       # finished while the socket was down
    fm.connect(server, c)                                      # new session
    await drain()
    assert rec.completions == []                               # core's reconcile settles it from the idle state instead


def test_a_failed_print_is_idle_and_normalises_to_failed(monkeypatch):
    server, c = u1(monkeypatch)
    server.start_print("a.gcode")
    server.fail_print("Move out of range")
    assert (c.is_idle, c.is_printing, c.state.state) == (True, False, "FAILED")


def test_a_klippy_shutdown_mid_print_latches_a_failure_that_survives_the_restart(monkeypatch):
    server, c = u1(monkeypatch)
    server.start_print("a.gcode")
    server.klippy_shutdown()
    assert c.state.print_state == "error" and c.state.state == "FAILED"
    server.klippy_restart()                                    # print_stats comes back as standby
    assert c.state.print_state == "error" and c.is_idle
    assert c.state.print_message == "Klipper shut down during the print"
    server.start_print("b.gcode")                              # the next print clears it
    assert c.state.print_state == "printing" and c.state.failure_latched is False


def test_a_klippy_restart_while_idle_latches_nothing(monkeypatch):
    server, c = u1(monkeypatch)
    server.klippy_restart()
    assert c.state.print_state == "standby" and c.state.failure_latched is False


def test_a_klippy_restart_mid_print_fails_it_too(monkeypatch):
    server, c = u1(monkeypatch)
    server.start_print("a.gcode")
    server.klippy_restart()
    assert c.state.print_state == "error" and c.state.print_message == "Klipper restarted during the print"


async def test_callbacks_get_a_copy_and_identical_frames_publish_once(monkeypatch):
    server, c, rec = await wired(monkeypatch)
    fm.connect(server, c)
    await drain()
    before = len(rec.states)
    snap = rec.states[-1]
    server.update(extruder={"temperature": 30.0})
    await drain()
    assert len(rec.states) == before + 1
    assert snap.extruder_temps[0] != 30.0                      # the earlier snapshot did not move with the live state
    assert snap is not c.state and snap.extruder_temps is not c.state.extruder_temps
    c._on_ws_message(None, fm.status_frame(extruder={"temperature": 30.0}))   # nothing core sees changed
    c._on_ws_message(None, fm.status_frame(gcode_move={"extrude_factor": 1.0}))
    await drain()
    assert len(rec.states) == before + 1


async def test_a_failing_callback_is_logged(monkeypatch, caplog):
    async def boom(_):
        raise RuntimeError("callback broke")
    server = fm.VirtualMoonraker(objects=fm.u1_objects())
    fm.install(monkeypatch, server)
    c = SnapmakerExtendedClient(ip_address=server.ip, on_state_change=boom)
    c._loop = asyncio.get_running_loop()
    with caplog.at_level(logging.ERROR):
        fm.connect(server, c)
        await wait_until(lambda: "callback failed" in caplog.text, what="the callback failure logged")
    assert "callback broke" in caplog.text


# --- BIZ-437: identity, discovery, health, auth -----------------------------------------------------------------------------

def test_identity_comes_from_printer_info_and_system_info(monkeypatch):
    _, c = u1(monkeypatch)
    out = c.serialize_state(7)
    assert (out["hostname"], out["model"], out["serial"], out["firmware"]) == ("snapmaker-u1", "Snapmaker U1", "U1SN0001", "0.0.0")


def test_firmware_falls_back_to_the_klipper_version_without_product_info(monkeypatch):
    server = fm.VirtualMoonraker(objects=plain_objects())
    server.system_info = {"cpu_info": {}}
    fm.install(monkeypatch, server)
    c = fm.connect(server, MoonrakerClient(ip_address=server.ip))
    assert c.serialize_state(1)["firmware"] == "v0.12.0-snapmaker-u1" and c.state.model is None


def test_the_u1_fingerprint():
    assert is_u1({"product_info": {"machine_type": "Snapmaker U1"}}, None)
    assert is_u1(None, ["print_stats", "print_task_config"])
    assert not is_u1({"product_info": {"machine_type": "Voron 2.4"}}, ["print_stats"])
    assert not is_u1(None, None)


class Net:
    def __init__(self, server: fm.VirtualMoonraker) -> None:
        self.server = server

    async def http_get_json(self, url: str, timeout: float):
        r = self.server.handle("GET", url)
        return r.status_code, r.json() if r.headers.get("content-type", "").startswith("application/json") else None


def add_server_info(server: fm.VirtualMoonraker) -> None:
    original = server.handle

    def handle(method, url, **kw):
        if url.endswith("/server/info"):
            import httpx
            return httpx.Response(200, json={"result": {"moonraker_version": "v0.9", "klippy_state": "ready"}},
                                  request=httpx.Request(method, url))
        return original(method, url, **kw)
    server.handle = handle


async def test_discovery_offers_a_u1_only_to_the_u1_plugin_and_any_klipper_box_to_the_generic_one():
    u1_box = fm.VirtualMoonraker(objects=fm.u1_objects())
    add_server_info(u1_box)
    found = await SnapmakerExtendedClient.discover_host(Net(u1_box), "192.0.2.20")
    assert found is not None and found.model == "Snapmaker U1"

    voron = fm.VirtualMoonraker(objects=plain_objects())
    voron.system_info = {"product_info": {"machine_type": "Voron 2.4"}}
    add_server_info(voron)
    assert await SnapmakerExtendedClient.discover_host(Net(voron), "192.0.2.21") is None
    assert await MoonrakerClient.discover_host(Net(voron), "192.0.2.21") is not None

    no_product = fm.VirtualMoonraker(objects=fm.u1_objects())     # no product info: the firmware's own object gives it away
    no_product.system_info = {}
    add_server_info(no_product)
    assert await SnapmakerExtendedClient.discover_host(Net(no_product), "192.0.2.22") is not None


def test_a_silent_link_is_dropped_after_the_stale_timeout(monkeypatch):
    server, c = u1(monkeypatch)
    ws = fm.FakeWebSocket()
    c._ws = ws
    last = c._last_message_at
    assert c.check_staleness(last + transport.STALE_TIMEOUT - 1) is False and c.connected
    assert c.check_staleness(last + transport.STALE_TIMEOUT + 1) is True
    assert ws.closed is True and c.connected is False
    assert c.check_staleness(last + 10 * transport.STALE_TIMEOUT) is False     # nothing to drop until a message arrives again


def test_connect_is_idempotent_and_disconnect_joins(monkeypatch):
    server = fm.VirtualMoonraker(objects=fm.u1_objects())
    fm.install(monkeypatch, server)
    with server.serve() as port:
        c = SnapmakerExtendedClient(ip_address="127.0.0.1", port=port)
        c.connect()
        c.connect()
        asyncio.run(wait_until(lambda: c.connected, what="connected"))
        assert server.connections == 1
        threads = list(c._threads)
        c.disconnect(timeout=5)
        assert not any(t.is_alive() for t in threads)


def test_a_polite_disconnect_closes_the_socket(monkeypatch):
    """The polite close only sends the close frame and shuts the socket down; the fd must still be closed once the reader
    exits, not left for the garbage collector."""
    server = fm.VirtualMoonraker(objects=fm.u1_objects())
    fm.install(monkeypatch, server)
    with server.serve() as port:
        c = SnapmakerExtendedClient(ip_address="127.0.0.1", port=port)
        c.connect()
        asyncio.run(wait_until(lambda: c.connected, what="connected"))
        raw = c._ws.sock.sock
        threads = list(c._threads)
        c.disconnect(timeout=5)
        assert not any(t.is_alive() for t in threads)
        assert raw.fileno() == -1


def test_a_polite_close_wakes_a_reader_blocked_in_select():
    """The reader thread waits in select (epoll on Linux) on the raw socket. Closing the fd from another thread drops it from
    the epoll set, so a reader not yet scheduled loses the wakeup (run_forever waited out ping_timeout and disconnect's join
    timed out under load); the close must shut the socket down and leave the fd open."""
    import selectors
    import socket
    import threading
    import websocket

    reader_end, peer = socket.socketpair()

    class Conn:                                   # stands in for websocket-client's WebSocket around the raw socket
        sock = reader_end
        sent_close = False

        def send_close(self, *a, **kw):
            self.sent_close = True

        def close(self, *a, **kw):                # closing the fd from this thread loses the reader's wakeup
            reader_end.close()

    app = websocket.WebSocketApp("ws://127.0.0.1:1/websocket")
    app.sock = Conn()
    woke, polling = threading.Event(), threading.Event()

    def read():
        sel = selectors.DefaultSelector()
        sel.register(reader_end, selectors.EVENT_READ)
        polling.set()
        try:
            if sel.select(10):                   # ping_timeout in run_forever
                woke.set()
        except (OSError, ValueError):            # the fd was closed under it: not woken either
            pass

    t = threading.Thread(target=read, daemon=True)
    t.start()
    assert polling.wait(2)
    transport._close_ws(app, polite=True)
    t.join(timeout=2)
    try:
        assert woke.is_set() and app.sock.sent_close and not app.keep_running
    finally:
        peer.close()
        reader_end.close()


def test_the_session_backs_off_with_the_shared_jittered_delay(monkeypatch):
    delays = []
    monkeypatch.setattr(transport, "reconnect_delay", lambda attempt: delays.append(attempt) or 0.01)
    server = fm.VirtualMoonraker(objects=fm.u1_objects(), api_key="right")
    with server.serve() as port:
        c = SnapmakerExtendedClient(ip_address="127.0.0.1", port=port, api_key="wrong")
        c.connect()
        try:
            asyncio.run(wait_until(lambda: len(delays) >= 3, what="three retries"))
        finally:
            c.disconnect(timeout=5)
    assert delays[:3] == [0, 1, 2]                             # failed sessions grow the backoff


async def test_a_rejected_api_key_is_its_own_state_and_the_test_connection_says_so(monkeypatch):
    server = fm.VirtualMoonraker(objects=fm.u1_objects(), api_key="right")
    monkeypatch.setattr(transport, "reconnect_delay", lambda attempt: 0.05)
    with server.serve() as port:
        c = SnapmakerExtendedClient(ip_address="127.0.0.1", port=port, api_key="wrong")
        c.connect()
        try:
            await wait_until(lambda: c.state.auth_failed, what="the 401")
            hint, reachable = await printer_setup.failure_hint(c)
        finally:
            c.disconnect()
    assert server.rejected_handshakes >= 1 and c.connected is False
    assert "rejected the API key" in hint and reachable is True


def test_klipper_not_ready_is_reported_as_the_connection_problem(monkeypatch):
    server, c = u1(monkeypatch)
    server.klippy_shutdown("MCU 'mcu' shutdown: Timer too close")
    assert c.connected is False
    assert "Klipper is not ready (state: shutdown)" in (c.connection_problem() or "")


# --- BIZ-438: capabilities, telemetry, console --------------------------------------------------------------------------------

def test_u1_capabilities(monkeypatch):
    server, c = u1(monkeypatch, fan=True)
    caps = c.get_capabilities()
    assert caps.multi_nozzle and caps.tool_select and caps.camera
    assert caps.fan_control is False and c.set_fan_speeds(50, 0, 0) is False   # unverified on the U1 (BIZ-434)


def test_generic_capabilities_follow_the_hardware(monkeypatch):
    _, bare = generic(monkeypatch, plain_objects())
    caps = bare.get_capabilities()
    assert not caps.camera and not caps.fan_control and not caps.multi_nozzle and not caps.tool_select
    server, fan = generic(monkeypatch, plain_objects(fan={"speed": 0.5}))
    server.webcams = [{"name": "cam", "enabled": True, "service": "mjpegstreamer", "stream_url": "/webcam/?action=stream"}]
    fan._ws_send("server.webcams.list")
    caps = fan.get_capabilities()
    assert caps.camera and caps.fan_control


def test_telemetry_speed_factor_chamber_active_tool_and_fan(monkeypatch):
    chamber = {"temperature_sensor chamber": {"temperature": 41.5}}
    server, c = u1(monkeypatch, fan=True)
    server.objects.update(chamber)
    c._ws_send("printer.objects.list")                         # the chamber appears: subscribed
    assert "temperature_sensor chamber" in server.subscribed
    server.update(gcode_move={"speed_factor": 1.5}, toolhead={"extruder": "extruder2"}, fan={"speed": 0.4},
                  **{"temperature_sensor chamber": {"temperature": 42.0}})
    out = c.serialize_state(1)
    assert (out["speed_factor"], out["active_tool"], out["fan_model"]) == (1.5, 2, 40)
    assert out["temperatures"]["chamber"] == 42.0


def test_no_chamber_means_no_chamber_reading(monkeypatch):
    _, c = u1(monkeypatch)
    assert "chamber" not in c.serialize_state(1)["temperatures"]


def test_cover_url_is_the_largest_thumbnail_of_the_printing_file(monkeypatch):
    files = {"parts/cube.gcode": {"data": b"G28\n", "modified": 1.0, "meta": {"thumbnails": [
        {"width": 32, "height": 32, "relative_path": ".thumbs/cube-32x32.png"},
        {"width": 300, "height": 300, "relative_path": ".thumbs/cube-300x300.png"}]}}}
    server, c = generic(monkeypatch, plain_objects(), files=files)
    server.start_print("parts/cube.gcode")
    asyncio.run(wait_until(lambda: c.state.cover_url, what="the cover"))
    assert c.serialize_state(1)["cover_url"] == "http://192.0.2.20:7125/server/files/gcodes/parts/.thumbs/cube-300x300.png"
    server.update(print_stats={"filename": ""})
    assert c.state.cover_url is None


def test_nozzle_setpoints_name_each_heater_on_a_multi_tool_printer(monkeypatch):
    server, c = u1(monkeypatch)
    assert c.set_nozzle_temp(210, tool=2) and server.gcode_scripts[-1] == "SET_HEATER_TEMPERATURE HEATER=extruder2 TARGET=210"
    assert c.set_nozzle_temp(0)
    assert server.gcode_scripts[-1].splitlines() == [f"SET_HEATER_TEMPERATURE HEATER={h} TARGET=0"
                                                     for h in ("extruder", "extruder1", "extruder2", "extruder3")]
    assert c.set_nozzle_temp(200, tool=4) is False


def test_a_single_tool_printer_keeps_m104(monkeypatch):
    server, c = generic(monkeypatch, plain_objects())
    assert c.set_nozzle_temp(205) and server.gcode_scripts[-1] == "M104 S205"


def test_a_script_outlasting_30_s_is_waited_for(monkeypatch):
    """A U1's G28 takes 77 s, and a pause/cancel waits for the running script: none can be interrupted, so giving up early would
    report a failure for a command the printer is carrying out."""
    server, c = u1(monkeypatch)
    waits, post = {}, httpx.post
    monkeypatch.setattr(httpx, "post", lambda url, **kw: waits.update({url.rsplit("/", 1)[1]: kw["timeout"]}) or post(url, **kw))
    assert c.home() and c.pause_print() and c.resume_print() and c.stop_print()
    c.start_print("x.gcode")
    assert {k: t.read for k, t in waits.items()} == {"script": 300, "pause": 300, "resume": 300, "cancel": 300, "start": 30}
    assert all(t.connect == 10 for t in waits.values())     # an unreachable printer still fails fast


def test_a_start_the_u1_refuses_with_a_200_is_a_failure(monkeypatch):
    """A busy U1 answers a start with HTTP 200 and `{"result": {"state": "error"}}`: that is a refusal, not a started job."""
    server, c = u1(monkeypatch)
    server.files.update({"a.gcode": {"data": b"G4 P1", "modified": 0.0}, "b.gcode": {"data": b"G4 P1", "modified": 0.0}})
    assert c.start_print("a.gcode")
    assert c.start_print("b.gcode") is False and server.started == ["a.gcode"]
    assert c._usage_file == "a.gcode"                     # the running print keeps its usage tracking


def test_extended_slot_macros_alone_do_not_offer_tool_select(monkeypatch):
    objs = {k: v for k, v in fm.u1_objects(tools=2, sensors=()).items() if k != "print_task_config"}      # macros T2..T31 only
    _server, c = generic(monkeypatch, objs, toolheads=2)
    assert len(c._extruders) == 2
    assert not c.get_capabilities().tool_select and c.select_tool(0) is False


def test_a_generic_printer_selects_the_tools_it_has_macros_for(monkeypatch):
    objs = {k: v for k, v in fm.u1_objects(tools=2, sensors=()).items() if k != "print_task_config"}
    objs["configfile"]["settings"].update({"gcode_macro t0": {}, "gcode_macro t1": {}})      # T0, T1 + the extended T2..T31
    server, c = generic(monkeypatch, objs, toolheads=2)
    assert c.get_capabilities().tool_select and c.select_tool(1) and server.gcode_scripts[-1] == "T1"
    assert server.objects["toolhead"]["extruder"] == "extruder1"
    assert c.select_tool(5) is False and server.gcode_scripts[-1] == "T1"           # a macro past the extruders is not a tool


def test_tool_select_uses_the_native_tool_commands(monkeypatch):
    server, c = u1(monkeypatch)
    assert not any(f"gcode_macro t{i}" in server.objects["configfile"]["settings"] for i in range(4))
    assert c.select_tool(3) and server.gcode_scripts[-1] == "T3"
    assert server.objects["toolhead"]["extruder"] == "extruder3"
    assert c.select_tool(7) is False and server.gcode_scripts[-1] == "T3"


def test_jog_is_one_script_and_a_refused_move_still_restores_absolute_mode(monkeypatch):
    server, c = u1(monkeypatch)
    server.update(toolhead={"homed_axes": "xyz"})
    assert c.jog("x", 10) and server.gcode_scripts == ["G91\nG1 X10\nG90"]
    assert server.objects["toolhead"]["position"][0] == 10.0
    assert c.jog("Y", 500) is False                         # out of range: Klipper aborts the script after its G91
    assert server.gcode_scripts[-1] == "G90" and server.objects["gcode_move"]["absolute_coordinates"] is True
    assert c.jog("E", 1) is False


def test_a_jog_reaches_the_u1s_own_travel_limits(monkeypatch):
    """The U1 travels Y to 335 and Z down to -6 (read from a live U1, U-30): a jog inside them is accepted, one past them refused."""
    server, c = u1(monkeypatch)
    server.update(toolhead={"homed_axes": "xyz"})
    assert c.jog("Y", 300) and server.objects["toolhead"]["position"][1] == 300.0
    assert c.jog("Y", 40) is False                                    # 340 > 335
    assert c.jog("Z", -5) and server.objects["toolhead"]["position"][2] == -5.0
    assert c.jog("Z", -2) is False                                    # -7 < -6


def test_forced_z_jog_declares_the_position_on_an_unhomed_axis_only(monkeypatch):
    server, c = u1(monkeypatch)
    assert c.jog_z(5, force=True) and server.gcode_scripts[-1] == "SET_KINEMATIC_POSITION Z=0\nG91\nG1 Z5\nG90"
    assert not any("M211" in s for s in server.gcode_scripts)
    server.update(toolhead={"homed_axes": "xyz"})
    assert c.jog_z(5, force=True) and server.gcode_scripts[-1] == "G91\nG1 Z5\nG90"


# --- BIZ-439: camera, runout, alarms, storage ------------------------------------------------------------------------------

def test_the_u1_camera_falls_back_to_its_own_stream_and_prefers_an_advertised_one(monkeypatch):
    server, c = u1(monkeypatch)
    assert c.camera_mjpeg_url == "http://192.0.2.20/webcam/stream.mjpg"
    server.webcams = [{"name": "u1", "enabled": True, "service": "mjpegstreamer", "stream_url": "/webcam/stream.mjpg",
                       "snapshot_url": "/webcam/snapshot.jpg"}]
    c._ws_send("server.webcams.list")
    assert c.camera_mjpeg_url == "http://192.0.2.20/webcam/stream.mjpg" and c._snapshot_url == "http://192.0.2.20/webcam/snapshot.jpg"


async def test_snapshots_come_from_the_snapshot_url_with_the_key_only_for_moonraker(monkeypatch):
    import httpx
    seen: list[tuple[str, dict]] = []

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            seen.append((str(request.url), dict(request.headers)))
            return httpx.Response(200, content=fm.JPEG, headers={"content-type": "image/jpeg"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=Transport(), **kw))
    c = SnapmakerExtendedClient(ip_address="192.0.2.20", api_key="k")
    c._apply_webcams([{"enabled": True, "service": "webrtc", "stream_url": "/webrtc", "snapshot_url": "/webcam/snapshot.jpg"}])
    assert await c.camera_snapshot() == fm.JPEG
    assert seen[-1][0] == "http://192.0.2.20/webcam/snapshot.jpg" and "x-api-key" not in seen[-1][1]
    c._apply_webcams([{"enabled": True, "service": "webrtc", "stream_url": "/webrtc",
                       "snapshot_url": "http://192.0.2.20:7125/webcam/snapshot.jpg"}])
    assert await c.camera_snapshot() == fm.JPEG
    assert seen[-1][1].get("x-api-key") == "k"


def test_a_runout_while_printing_raises_a_warning_and_explains_the_pause(monkeypatch):
    server, c = u1(monkeypatch)
    server.start_print("a.gcode")
    assert all(a.code != "FILAMENT_RUNOUT" for a in c.get_alarms())
    server.runout("e1_filament")
    assert c.state.print_state == "paused"
    alarms = {a.code: a for a in c.get_alarms()}
    assert alarms["FILAMENT_RUNOUT"].severity == "warning" and "e1_filament" in alarms["FILAMENT_RUNOUT"].message
    assert alarms["FILAMENT_RUNOUT"].help_url


def test_sensor_partial_frames_merge_enabled_and_detected(monkeypatch):
    """Moonraker sends partial diffs: disabling a sensor mid-runout clears the warning, and an empty reading from a disabled
    sensor (Klipper still reports it) is no runout."""
    server, c = u1(monkeypatch)
    server.start_print("a.gcode")
    server.runout("e1_filament", pause=False)
    assert any(a.code == "FILAMENT_RUNOUT" for a in c.get_alarms())
    server.update(**{"filament_switch_sensor e1_filament": {"enabled": False}})
    assert all(a.code != "FILAMENT_RUNOUT" for a in c.get_alarms())
    server.update(**{"filament_switch_sensor e1_filament": {"filament_detected": False}})
    assert all(a.code != "FILAMENT_RUNOUT" for a in c.get_alarms())
    server.update(**{"filament_switch_sensor e1_filament": {"enabled": True}})
    assert any(a.code == "FILAMENT_RUNOUT" for a in c.get_alarms())


def test_an_empty_sensor_while_idle_is_no_alarm(monkeypatch):
    server, c = u1(monkeypatch)
    server.runout("e2_filament", pause=False)
    assert c.get_alarms() == []


def test_klipper_alarms_carry_a_help_link_and_startup_is_a_warning():
    from app.plugins._protocols.moonraker.alarms import klipper_alarms
    startup = klipper_alarms({"state": "startup", "state_message": ""}, None)
    assert [(a.code, a.severity) for a in startup] == [("KLIPPER_STARTUP", "warning")]
    shutdown = klipper_alarms({"state": "shutdown", "state_message": "MCU lost"}, {"state": "error", "message": "x"})
    assert all(a.help_url and a.help_url.startswith("https://www.klipper3d.org/") for a in shutdown)


def test_storage_info_reports_the_gcodes_disk_usage(monkeypatch):
    server, c = u1(monkeypatch)
    assert c.storage_info() == {"total": 30_000_000_000, "used": 5_000_000_000, "free": 25_000_000_000}
    server.fail_paths["/server/files/directory"] = 500
    assert c.storage_info() is None


# --- BIZ-436: measured usage ----------------------------------------------------------------------------------------------

def test_print_usage_is_klippers_filament_used_and_total_duration(monkeypatch):
    server, c = u1(monkeypatch)
    server.files["a.gcode"] = {"data": b"G4 P1\n", "modified": 1_759_000_000.0}
    assert c.print_usage() is None
    assert c.start_print("a.gcode")
    server.progress(0.5, filament_used=1234.5, duration=600.0)
    usage = c.print_usage()
    assert usage is not None and (usage.filament_mm, usage.duration_s) == (1234.5, 600.0)
    server.finish_print()
    assert c.print_usage() is not None                  # still the finished print's: read as the print ends


def test_print_usage_never_reports_another_prints_counters(monkeypatch):
    """Klipper keeps the last print's filament_used until the next print resets it; a reading taken before the new start reaches
    Klipper, or a print this client did not start (another client, a Themis restart), is not this attempt's usage."""
    server, c = u1(monkeypatch)
    server.start_print("other.gcode", filament_used=900.0)   # started outside this client
    assert c.print_usage() is None
    server.finish_print()
    monkeypatch.setattr(c, "_post", lambda *a, **k: True)    # the start is accepted, Klipper hasn't reported it yet
    assert c.start_print("b.gcode")
    assert c.state.filename == "other.gcode" and c.state.filament_used == 900.0
    assert c.print_usage() is None                           # A's 900 mm are not B's
    server.start_print("b.gcode", filament_used=12.0)
    assert c.print_usage().filament_mm == 12.0


def test_a_restarted_client_reports_no_usage_for_a_print_already_running(monkeypatch):
    server, c = u1(monkeypatch)
    server.start_print("a.gcode", filament_used=300.0)
    fresh = fm.connect(server, SnapmakerExtendedClient(ip_address=server.ip))
    assert fresh.state.filament_used == 300.0 and fresh.print_usage() is None


def test_the_completion_rereads_the_tool_data(monkeypatch):
    server, c = u1(monkeypatch)
    server.start_print("a.gcode")
    before = len(server.rpc)
    server.finish_print()
    assert ("printer.objects.query", {"objects": {"print_task_config": None, "exception_manager": None}}) in server.rpc[before:]


def test_json_rpc_replies_and_frames_survive_odd_payloads(monkeypatch):
    _, c = u1(monkeypatch)
    for frame in ("[]", "null", json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"objects": ["filament_motion_sensor m", 3]}})):
        c._on_ws_message(None, frame)
    assert "filament_motion_sensor m" in c._optional_objects


@pytest.mark.parametrize("name", ["heater_generic chamber", "temperature_fan Chamber_Fan"])
def test_chamber_objects_are_recognised(monkeypatch, name):
    _, c = u1(monkeypatch)
    c._apply_object_list([name, "temperature_sensor mcu"])
    assert name in c._optional_objects and "temperature_sensor mcu" not in c._optional_objects


def test_the_camera_key_goes_only_to_moonrakers_own_host_and_port(monkeypatch):
    _, c = u1(monkeypatch)
    c._api_key = "k"
    base = c._http_base
    assert c._camera_headers(f"{base}/webcam/stream").get("X-Api-Key") == "k"
    host = base.split("://", 1)[1]
    for url in (f"http://{host}@evil.example/x", f"http://{host.split(':')[0]}:8080/stream", "http://evil.example/x"):
        assert c._camera_headers(url) == {}, url
