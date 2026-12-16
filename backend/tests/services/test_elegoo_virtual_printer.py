"""The real ElegooCentauriClient driven against the virtual SDCP printer (tests/virtual_printers/fake_sdcp.py): commands and their
acks (incl. the trailing-\\x01 RequestID and Data.Data.Ack quirks), refusals with their reasons, the deferred stop, files, upload,
video, events with a running loop, and the connection lifecycle over a real socket (BIZ-424, -426, -427, -428, -430, -431)."""
from __future__ import annotations

import asyncio
import hashlib
import json

import pytest
import websocket

from app.plugins.elegoo_centauri import client as elegoo
from app.plugins.elegoo_centauri.client import ElegooCentauriClient
from app.services.abstract_printer_client import CommandRejected
from tests.virtual_printers import fake_sdcp
from tests.virtual_printers.fake_sdcp import VirtualSdcp
from tests.waiting import wait_until


@pytest.fixture
def printer() -> VirtualSdcp:
    p = VirtualSdcp()
    p.files["/local/Cube.gcode"] = {"data": b"G28\n", "CreateTime": 1_790_852_301, "TotalLayers": 120, "EstFilamentLength": 1234.5}
    return p


@pytest.fixture
def client(monkeypatch, printer) -> ElegooCentauriClient:
    return fake_sdcp.install(monkeypatch, printer)


def _last(printer: VirtualSdcp, cmd: int) -> dict:
    return [d for c, d in printer.requests if c == cmd][-1]


# --------------------------------------------------------------------------- print control

def test_start_sends_the_local_path_and_the_per_printer_options_and_the_printer_starts(client, printer):
    assert client.start_print("Cube.gcode") is True

    assert _last(printer, 128) == {"Filename": "/local/Cube.gcode", "StartLayer": 0, "Calibration_switch": 1,
                                   "PrintPlatformType": 4, "Tlp_Switch": 0}
    assert printer.print_status == fake_sdcp.LEVELING
    assert client.state.print_state == "leveling" and client.is_printing


def test_start_honours_the_printers_own_print_settings(monkeypatch, printer):
    client = fake_sdcp.install(monkeypatch, printer, bed_type=2, bed_leveling="0", timelapse="1")

    assert client.start_print("Cube.gcode") is True

    sent = _last(printer, 128)
    assert (sent["Calibration_switch"], sent["PrintPlatformType"], sent["Tlp_Switch"]) == (0, 2, 1)
    assert client.state.print_state == "printing"


def test_a_legacy_absolute_id_still_starts(client, printer):
    assert client.start_print("/local//Cube.gcode") is True
    assert _last(printer, 128)["Filename"] == "/local/Cube.gcode"


@pytest.mark.parametrize("bad", ["../etc/passwd", "/etc/passwd", "a/../../b.gcode", "%2e%2e/x.gcode", "x\n.gcode", ""])
def test_start_refuses_an_unsafe_file_id_without_sending_anything(client, printer, bad):
    with pytest.raises(ValueError):
        client.start_print(bad)
    assert not [c for c, _ in printer.requests if c == 128]


def test_a_refused_start_raises_with_the_printers_reason(client, printer):
    with pytest.raises(CommandRejected, match="file was not found on the printer.*code 2"):
        client.start_print("Missing.gcode")
    assert printer.print_status == fake_sdcp.IDLE


def test_pause_resume_and_stop_move_the_printer_and_the_client(client, printer):
    client.start_print("Cube.gcode")
    printer.finish_calibration()
    assert client.pause_print() is True
    assert (printer.print_status, client.state.print_state) == (fake_sdcp.PAUSED, "paused")
    assert client.resume_print() is True
    assert (printer.print_status, client.state.print_state) == (fake_sdcp.PRINTING, "printing")
    assert client.stop_print() is True
    assert (printer.print_status, client.state.print_state, client.state.state) == (fake_sdcp.CANCELLED, "cancelled", "FAILED")


def test_a_command_the_printer_refuses_is_an_error_with_its_code_not_a_silent_false(client, printer):
    with pytest.raises(CommandRejected, match="refused the pause command \\(code 1\\)"):
        client.pause_print()                                  # idle: nothing to pause


def test_an_answer_on_the_error_topic_is_a_refusal_even_with_ack_0(client, printer):
    printer.error_topic.add(131)
    client.start_print("Cube.gcode")
    printer.finish_calibration()
    client.pause_print()
    with pytest.raises(CommandRejected, match="reported an error for the resume command"):
        client.resume_print()


def test_no_answer_is_reported_as_a_timeout(client, printer, monkeypatch):
    monkeypatch.setattr(elegoo, "_ACK_TIMEOUT", 0.05)
    printer.silent.add(130)
    with pytest.raises(CommandRejected, match="did not answer the stop command"):
        client.stop_print()
    assert client._pending == {}                              # the waiter was cleaned up


async def test_a_link_that_drops_mid_command_is_not_reported_as_a_timeout(client, printer, monkeypatch):
    import threading
    printer.silent.add(129)
    result: list = []
    t = threading.Thread(target=lambda: result.append(client.pause_print()))
    t.start()
    await wait_until(lambda: bool(client._pending))        # the command is waiting for its answer
    client._on_ws_close(client._ws, 1006, "gone")          # the link drops (websocket-client's close callback)
    await asyncio.to_thread(t.join, 5)
    assert result == [False]                               # not connected, not "did not answer within 10 s"


def test_a_send_that_fails_is_not_reported_as_a_timeout(client, printer, monkeypatch):
    monkeypatch.setattr(client._ws, "send", lambda *_: (_ for _ in ()).throw(OSError("broken pipe")))
    assert client.pause_print() is False


async def test_disconnect_on_the_event_loop_does_not_wait_for_stuck_threads():
    import threading
    import time
    release = threading.Event()
    stuck = threading.Thread(target=release.wait, daemon=True)   # e.g. a TCP connect to an offline printer
    stuck.start()
    client = ElegooCentauriClient(ip_address="192.0.2.1")
    client._threads = [stuck]
    started = time.monotonic()
    client.disconnect()
    elapsed = time.monotonic() - started
    release.set()
    assert elapsed < 1.0


def test_commands_return_false_when_not_connected():
    client = ElegooCentauriClient(ip_address="192.0.2.1")
    assert (client.pause_print(), client.set_bed_temp(60), client.set_fan_speeds(1, 2, 3), client.home()) == (False,) * 4


def test_a_stop_during_bed_calibration_is_accepted_and_lands_when_calibration_ends(client, printer):
    client.start_print("Cube.gcode")
    assert client.state.print_state == "leveling"

    assert client.stop_print() is True                        # acked: core may cancel the job now
    assert printer.deferred_stop and client.state.print_state == "leveling"
    printer.finish_calibration()
    assert client.state.print_state == "cancelled"


# --------------------------------------------------------------------------- console

def test_home_and_jog_send_the_axis_commands(client, printer):
    assert client.home() and client.jog_z(5.0) and client.jog("x", -10) and client.home_axes("y")
    axis = [(c, d) for c, d in printer.requests if c in (401, 402)]
    assert axis == [(402, {"Axis": "XYZ"}), (401, {"Axis": "Z", "Step": 5.0}), (401, {"Axis": "X", "Step": -10}),
                    (402, {"Axis": "Y"})]
    assert client.jog("E", 1) is False and client.home_axes("XY") is False


def test_light_echoes_the_reported_accent_colour(client, printer):
    printer.rgb = [255, 128, 0]
    printer.push_status()

    assert client.set_chamber_light(True) is True

    assert _last(printer, 403) == {"LightStatus": {"SecondLight": True, "RgbLight": [255, 128, 0]}}
    assert printer.rgb == [255, 128, 0] and client.state.chamber_light is True


def test_light_never_sends_a_guessed_accent_colour(monkeypatch, client, printer):
    monkeypatch.setattr(elegoo, "_RGB_WAIT", 0.01)
    printer.rgb = None                                        # this firmware never reports RgbLight
    client._on_ws_open(None)                                  # a fresh session: nothing reported yet
    printer.push_status()

    client.set_chamber_light(False)

    assert _last(printer, 403) == {"LightStatus": {"SecondLight": False}}


def test_fan_change_sends_only_the_fan_that_changed(client, printer):
    printer.fans = {"ModelFan": 40, "AuxiliaryFan": 30, "BoxFan": 20}
    printer.push_status()

    assert client.set_fan_speeds(80, 30, 20) is True

    assert _last(printer, 403) == {"TargetFanSpeed": {"ModelFan": 80}}
    assert printer.fans == {"ModelFan": 80, "AuxiliaryFan": 30, "BoxFan": 20}
    client.set_fan_speeds(80, 30, 20)                         # nothing differs: re-assert all three
    assert _last(printer, 403) == {"TargetFanSpeed": {"ModelFan": 80, "AuxiliaryFan": 30, "BoxFan": 20}}


def test_bed_setpoint(client, printer):
    assert client.set_bed_temp(95) is True
    assert printer.temps["TempTargetHotbed"] == 95.0 and client.state.temperatures["bed_target"] == 95.0


# --------------------------------------------------------------------------- video

def test_video_stream_start_returns_the_printers_url_and_stop_disables_it(client, printer):
    printer.video_url = "http://192.0.2.40:3031/video?session=1"
    assert client.start_video_stream(timeout=1).startswith("http://192.0.2.40:3031/video?session=1")
    assert printer.video_enabled and client.camera_mjpeg_url == "http://192.0.2.40:3031/video?session=1"
    client.ping_video_stream()
    client.stop_video_stream()
    assert [d for c, d in printer.requests if c == 386] == [{"Enable": 1}, {"Enable": 1}, {"Enable": 0}]
    assert printer.video_enabled is False


def test_a_printer_that_never_answers_cmd_386_is_probed_and_a_refusing_camera_port_is_unavailable(client, printer, monkeypatch):
    from app.services.abstract_printer_client import CameraUnavailable
    printer.silent.add(386)
    probed = []

    def refuse(addr, timeout=None):
        probed.append(addr)
        raise ConnectionRefusedError(addr)
    monkeypatch.setattr(elegoo.socket, "create_connection", refuse)
    with pytest.raises(CameraUnavailable, match="port 3031"):
        client.start_video_stream(timeout=0.01)
    assert probed == [("192.0.2.40", 3031)]


def test_a_silent_printer_with_a_listening_camera_port_falls_back_to_the_known_url(client, printer, monkeypatch):
    import contextlib
    printer.silent.add(386)
    monkeypatch.setattr(elegoo.socket, "create_connection", lambda addr, timeout=None: contextlib.nullcontext())
    assert client.start_video_stream(timeout=0.01).startswith("http://192.0.2.40:3031/video?t=")


# --------------------------------------------------------------------------- files

def test_list_files_gives_ids_relative_to_local_with_metadata_and_folders(client, printer):
    printer.files["/local/sub/inner.gcode"] = {"data": b"G0\n"}
    files = {f.id: f for f in client.list_files("/")}

    assert set(files) == {"Cube.gcode", "sub"}
    cube = files["Cube.gcode"]
    assert (cube.name, cube.size, cube.is_dir, cube.metadata) == ("Cube.gcode", 4, False, {"filament_mm": 1234.5})
    assert cube.modified_at == "2026-10-01T10:58:21+00:00"
    assert files["sub"].is_dir is True
    assert [f.id for f in client.list_files("sub")] == ["sub/inner.gcode"]
    assert client.start_print("sub/inner.gcode") and _last(printer, 128)["Filename"] == "/local/sub/inner.gcode"


def test_list_files_refuses_an_unsafe_directory(client):
    with pytest.raises(ValueError):
        client.list_files("../")


def test_delete_removes_the_file_on_the_printer(client, printer):
    assert client.delete_file("Cube.gcode") is True
    assert _last(printer, 259) == {"FileList": ["/local/Cube.gcode"], "FolderList": []}
    assert "/local/Cube.gcode" not in printer.files


def test_delete_refuses_unsafe_ids_and_reports_a_refusal(client, printer):
    for bad in ("../x", "/etc/passwd", ""):
        with pytest.raises(ValueError):
            client.delete_file(bad)
    assert not [c for c, _ in printer.requests if c == 259]
    with pytest.raises(CommandRejected, match="refused the delete command"):
        client.delete_file("Gone.gcode")


def test_upload_in_chunks_lands_the_whole_file(client, printer):
    data = bytes(range(256)) * 10_000                          # 2.44 MiB: three chunks
    assert client.upload_file(data, "Big.gcode") is True
    assert printer.files["/local/Big.gcode"]["data"] == data
    assert [u["Offset"] for u in printer.uploads] == ["0", str(1 << 20), str(2 << 20)]
    assert {u["S-File-MD5"] for u in printer.uploads} == {hashlib.md5(data).hexdigest()}
    assert len({u["Uuid"] for u in printer.uploads}) == 1


def test_an_upload_failing_midway_deletes_the_partial_file(client, printer):
    printer.fail_upload_at = 1 << 20
    assert client.upload_file(b"A" * (3 << 20), "Big.gcode") is False
    assert "/local/Big.gcode" not in printer.files
    assert _last(printer, 259) == {"FileList": ["/local/Big.gcode"], "FolderList": []}


@pytest.mark.parametrize("failure", ["unreachable", "garbage"])
def test_an_upload_whose_printer_vanishes_or_answers_garbage_fails_and_cleans_up(client, printer, failure):
    printer.fail_upload_at = 1 << 20
    printer.upload_failure = failure
    assert client.upload_file(b"A" * (3 << 20), "Big.gcode") is False
    assert "/local/Big.gcode" not in printer.files
    assert _last(printer, 259) == {"FileList": ["/local/Big.gcode"], "FolderList": []}


def test_the_mainboard_id_from_the_attributes_is_sent_with_every_command(client, printer):
    assert client.state.mainboard_id == fake_sdcp.MAINBOARD
    client.home()
    assert printer.request_mainboards[-1] == fake_sdcp.MAINBOARD


def test_an_upload_refused_at_the_first_chunk_deletes_nothing(client, printer):
    printer.fail_upload_at = 0
    assert client.upload_file(b"A" * 10, "Small.gcode") is False
    assert not [c for c, _ in printer.requests if c == 259]


# --------------------------------------------------------------------------- events (running loop)

class _Recorder:
    def __init__(self) -> None:
        self.states: list[str] = []
        self.completions = 0

    async def on_state(self, state) -> None:
        self.states.append(f"{state.print_state}/{'up' if state.connected else 'down'}")

    async def on_complete(self, state) -> None:
        self.completions += 1


def _wired(monkeypatch, printer) -> tuple[ElegooCentauriClient, _Recorder]:
    rec = _Recorder()
    client = ElegooCentauriClient(ip_address=printer.ip, on_state_change=rec.on_state, on_print_complete=rec.on_complete)
    client._loop = asyncio.get_running_loop()
    printer.client = client
    client._ws = printer                                      # type: ignore[assignment]
    monkeypatch.setattr("httpx.post", printer.http_post)
    return client, rec


async def test_a_print_finishing_fires_one_completion_and_state_changes(monkeypatch, printer):
    client, rec = _wired(monkeypatch, printer)
    client._on_ws_open(None)
    client.start_print("Cube.gcode")
    printer.finish_calibration()
    printer.finish_print()
    printer.push_status()                                     # FINISH repeats: still one completion

    await wait_until(lambda: rec.completions == 1 and "complete/up" in rec.states, what="completion dispatched")
    assert rec.completions == 1
    assert rec.states[:3] == ["standby/up", "leveling/up", "printing/up"]


async def test_connecting_to_a_printer_resting_in_finish_reports_no_completion(monkeypatch, printer):
    printer.print_status = fake_sdcp.COMPLETE
    client, rec = _wired(monkeypatch, printer)
    client._on_ws_open(None)                                  # first frame (GET_STATUS reply) is FINISH
    printer.push_status()
    client._on_ws_open(None)                                  # and after a reconnect, again
    await wait_until(lambda: rec.states, what="state dispatched")
    assert client.state.print_state == "complete" and rec.completions == 0


async def test_a_cancel_that_falls_back_to_standby_stays_failed_until_the_next_print(monkeypatch, printer):
    client, rec = _wired(monkeypatch, printer)
    client._on_ws_open(None)
    client.start_print("Cube.gcode")
    printer.finish_calibration()
    client.stop_print()
    printer.go_idle()                                         # the printer is back at standby before the queue looks

    assert (client.state.print_state, client.state.state, client.is_idle) == ("cancelled", "FAILED", True)
    client.start_print("Cube.gcode")
    assert client.state.print_state == "leveling"
    await wait_until(lambda: "cancelled/up" in rec.states, what="cancel dispatched")
    assert rec.completions == 0


async def test_disconnect_publishes_the_lost_connection(monkeypatch, printer):
    client, rec = _wired(monkeypatch, printer)
    client._on_ws_open(None)
    client.disconnect()
    await wait_until(lambda: rec.states and rec.states[-1] == "standby/down", what="disconnect dispatched")
    assert client.connected is False


async def test_garbage_in_a_status_frame_drops_the_field_not_the_frame(monkeypatch, printer):
    client, rec = _wired(monkeypatch, printer)
    frame = printer.status_frame()
    frame["Status"]["PrintInfo"].update(Status=13, TotalLayer="many", CurrentTicks="soon", Filename="Cube.gcode")
    frame["Status"]["CurrentFanSpeed"] = {"ModelFan": "fast", "AuxiliaryFan": 30}
    client._on_ws_message(None, json.dumps(frame))
    assert (client.state.print_state, client.state.filename, client.state.total_layers) == ("printing", "Cube.gcode", None)
    assert (client.state.fan_model, client.state.fan_aux) == (0, 30)


# --------------------------------------------------------------------------- lifecycle over a real socket

async def test_connect_reconnects_after_a_drop_and_disconnect_stops_and_joins(monkeypatch):
    monkeypatch.setattr(elegoo, "reconnect_delay", lambda attempt, rand=None: 0.05)
    printer = VirtualSdcp(ip="127.0.0.1")
    with printer.serve() as port:
        rec = _Recorder()
        client = ElegooCentauriClient(ip_address="127.0.0.1", port=port, on_state_change=rec.on_state)
        client.connect(asyncio.get_running_loop())
        client.connect(asyncio.get_running_loop())            # idempotent: no second pair of threads
        await wait_until(lambda: client.connected and client.state.machine_name == "Centauri Carbon", what="connected")
        assert printer.connections == 1 and len(client._threads) == 2

        printer.drop()
        await wait_until(lambda: printer.connections == 2 and client.connected, what="reconnected")
        await wait_until(lambda: rec.states[-2:] == ["standby/down", "standby/up"], what="drop and reconnect published")

        threads = list(client._threads)
        raw = client._ws.sock.sock
        await asyncio.to_thread(client.disconnect, 5)        # off the loop: on it, disconnect joins for only 0.1 s
        assert not any(t.is_alive() for t in threads)
        assert client.connected is False
        assert raw.fileno() == -1                             # the polite close released the socket, not left it to the GC
        await wait_until(lambda: printer.open_connections == 0, what="socket closed")
        assert printer.connections == 2                       # it stayed down


def test_a_polite_close_wakes_a_reader_blocked_in_select():
    """The reader thread waits in select (epoll on Linux) on the raw socket. Closing the fd from another thread drops it from
    the epoll set, so a reader not yet scheduled loses the wakeup; the close must shut the socket down and leave the fd open."""
    import selectors
    import socket
    import threading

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
    elegoo._close_ws(app, polite=True)
    t.join(timeout=2)
    try:
        assert woke.is_set() and app.sock.sent_close and not app.keep_running
    finally:
        peer.close()
        reader_end.close()


async def test_a_silent_printer_goes_stale_and_is_reconnected(monkeypatch):
    monkeypatch.setattr(elegoo, "reconnect_delay", lambda attempt, rand=None: 0.05)
    monkeypatch.setattr(elegoo, "_TICK", 0.02)
    monkeypatch.setattr(elegoo, "STALE_TIMEOUT", 0.3)
    printer = VirtualSdcp(ip="127.0.0.1")
    with printer.serve() as port:
        client = ElegooCentauriClient(ip_address="127.0.0.1", port=port)
        client.connect(asyncio.get_running_loop())
        try:
            await wait_until(lambda: client.connected, what="connected")
            printer.muted = True                              # socket open, nothing arrives
            await wait_until(lambda: not client.connected, timeout=5, what="marked stale")
            printer.muted = False
            await wait_until(lambda: printer.connections >= 2 and client.connected, timeout=5, what="reconnected")
        finally:
            client.disconnect()


def test_check_staleness_only_fires_after_the_timeout():
    client = ElegooCentauriClient(ip_address="192.0.2.1")
    assert client.check_staleness(1000.0) is False            # nothing received yet: not stale, just connecting
    client._last_message_at = 1000.0
    with client._lock:
        client.state.connected = True
    assert client.check_staleness(1000.0 + elegoo.STALE_TIMEOUT - 1) is False and client.connected
    assert client.check_staleness(1000.0 + elegoo.STALE_TIMEOUT) is True and not client.connected


def test_reconnect_delay_backs_off_with_jitter_and_a_cap():
    assert elegoo.reconnect_delay(0, lambda: 0.5) == elegoo._RECONNECT_MIN
    assert elegoo.reconnect_delay(3, lambda: 0.5) == 8 * elegoo._RECONNECT_MIN
    assert elegoo.reconnect_delay(50, lambda: 0.5) == elegoo._RECONNECT_MAX
    assert elegoo.reconnect_delay(2, lambda: 0.0) == 0.75 * 4 and elegoo.reconnect_delay(2, lambda: 1.0) == 1.25 * 4


def test_control_endpoint_names_the_sdcp_socket():
    assert ElegooCentauriClient(ip_address="192.0.2.9", port="3030").control_endpoint() == ("192.0.2.9", 3030)
