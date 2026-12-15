"""Elegoo Centauri Carbon — SDCP contract suite.

Every assumption `ElegooCentauriClient` (and the virtual printer, `tests/virtual_printers/fake_sdcp.py`) makes about the
printer, checked against a real one at the wire level with an independent probe (`sdcp_probe.py`). Each test names the
assumption it checks (C-xx, listed in README.md). A failure means the printer differs from what Themis assumes: the printed
observations and the capture files are the evidence for fixing the client and the virtual printer together.

Tiers (each needs the one before it to be meaningful, but runs on its own):
  read-only (default)            connect, ask for status/attributes, read the camera
  THEMIS_VERIFY_ALLOW_WRITE=1    refused commands, light and fan (restored), uploads/deletes of its own sacrificial files
  THEMIS_VERIFY_ALLOW_MOTION=1   homing, jogging, bed setpoint (back to 0) — printer idle, bed clear
  THEMIS_VERIFY_ALLOW_PRINT=1    (+ WRITE) uploads, starts, pauses and stops a sacrificial dwell-only print — printer idle,
                                 plate clear; with MOTION too, a start with bed levelling (heats and probes the bed)
  THEMIS_VERIFY_SLOW=1           multi-minute observations (idle link, camera timeout)

Each run writes `captures/elegoo-<time>.jsonl` (every frame, both directions) and `elegoo-<time>-findings.json` (what each
test observed). Run with `python protocol_verification/run_elegoo.py <printer-ip> [--write --motion --print --slow]`.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from app.plugins.elegoo_centauri.client import (
    _ACTIVE, _PRINT_INFO_STATE, _START_ACK_REASONS, ElegooCentauriClient, _relative_id, derive_print_state,
)
from protocol_verification.sdcp_probe import SdcpProbe, current_codes, print_code, status_of, upload_ok

ACTIVE_CODES = {code for code, name in _PRINT_INFO_STATE.items() if name in _ACTIVE}      # 1, 5, 6, 13, 20
CANCELLED_CODES = {code for code, name in _PRINT_INFO_STATE.items() if name == "cancelled"}  # 8, 14
COMPLETE_CODE, PRINTING_CODE, PAUSED_CODE, LEVELING_CODE = 9, 13, 6, 20
NOT_FOUND = 2   # SDCP V3 START_PRINT Ack: "file not found" (_START_ACK_REASONS[2])
BUSY = 1        # SDCP V3 START_PRINT Ack: "busy" (_START_ACK_REASONS[1])


def _dwell_gcode(seconds: int) -> bytes:
    """A print that does nothing physical: comments and G4 dwells only (no heating, no moves)."""
    body = "; themis SDCP contract test - safe to delete. No heating, no moves: dwell only.\n"
    return (body + "G4 S2\n" * max(1, seconds // 2)).encode()


def _name(tag: str) -> str:
    return f"themis-contract-{tag}-{int(time.time())}.gcode"


# ---------------------------------------------------------------------------------------------------------------- fixtures

def _capture_paths() -> tuple[Path | None, Path | None]:
    if os.environ.get("THEMIS_VERIFY_CAPTURE") == "0":
        return None, None
    base = Path(os.environ.get("THEMIS_VERIFY_CAPTURE_DIR") or Path(__file__).parent / "captures")
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return base / f"elegoo-{stamp}.jsonl", base / f"elegoo-{stamp}-findings.json"


@pytest.fixture(scope="module")
def probe(elegoo_cfg):
    capture, findings = _capture_paths()
    p = SdcpProbe(elegoo_cfg["host"], elegoo_cfg["port"], capture=capture, findings=findings)
    if capture:
        print(f"\nSDCP capture: {capture}\nfindings:     {findings}")
    try:
        p.connect()
    except Exception as exc:
        pytest.fail(f"C-01: could not open {p.ws_url}: {exc!r}")
    p.request(1, {})                     # attributes (also teaches the probe the MainboardID)
    yield p
    p.write_findings()
    p.close()


@pytest.fixture(scope="module")
def elegoo_client(elegoo_cfg):
    c = ElegooCentauriClient(ip_address=elegoo_cfg["host"], port=elegoo_cfg["port"])
    c.connect()
    deadline = time.time() + 15
    while not (c.connected and c.state.mainboard_id) and time.time() < deadline:
        time.sleep(0.1)
    yield c
    c.disconnect()


def _idle(probe: SdcpProbe) -> dict:
    """The current status, skipping the test unless the printer is idle (nothing printing, levelling or paused)."""
    s = probe.status()
    if current_codes(s) not in ([0], []) or print_code(s) in ACTIVE_CODES:
        pytest.skip(f"printer is not idle (CurrentStatus {current_codes(s)}, PrintInfo.Status {print_code(s)})")
    return s


def _ack(probe: SdcpProbe, cmd: int, data: dict, what: str) -> int:
    reply = probe.request(cmd, data)
    assert reply is not None, f"{what}: the printer never answered Cmd {cmd} (the client would report a 10 s timeout)"
    assert reply.ack is not None, f"{what}: answer has no Ack at Data.Result / Data.Ack / Data.Data.Ack: {reply.frame.data}"
    return reply.ack


def _list_local(probe: SdcpProbe) -> dict[str, dict]:
    reply = probe.request(258, {"Url": "/local/"})
    assert reply is not None and reply.ack == 0, "GET_FILE_LIST failed"
    # Keyed as the client keys them: relative to /local/, whether the printer lists `/local//x`, `/local/x` or bare `x`.
    return {_relative_id(str(e.get("name")), ""): e for e in reply.payload.get("FileList") or [] if isinstance(e, dict)}


def _delete(probe: SdcpProbe, name: str) -> int | None:
    reply = probe.request(259, {"FileList": [f"/local/{name}"], "FolderList": []})
    return reply.ack if reply else None


def _stop_if_running(probe: SdcpProbe) -> None:
    s = probe.status()
    if print_code(s) in ACTIVE_CODES:
        probe.request(130, {})
        probe.wait_status(lambda st: print_code(st) not in ACTIVE_CODES, timeout=300)


def _timeline(probe: SdcpProbe, mark: int) -> list[tuple[float, list, int | None]]:
    """(t, CurrentStatus, PrintInfo.Status) for every status frame since `mark`, consecutive duplicates removed."""
    out: list[tuple[float, list, int | None]] = []
    for t, s in probe.statuses(mark):
        row = (round(t, 1), current_codes(s), print_code(s))
        if not out or out[-1][1:] != row[1:]:
            out.append(row)
    return out


def _client_states(timeline: list[tuple[float, list, int | None]]) -> list[str]:
    """What the client's derive_print_state makes of a timeline (consecutive duplicates removed)."""
    prev: str | None = None
    out: list[str] = []
    for _t, codes, pi in timeline:
        prev = derive_print_state(codes, pi, prev)
        if not out or out[-1] != prev:
            out.append(prev)
    return out


# ============================================================================================================== read-only

def test_c01_websocket_and_attributes(probe):
    """C-01/C-02: ws://<ip>:3030/websocket accepts a connection; Cmd 1 brings an `sdcp/attributes/<MainboardID>` frame with
    MainboardID, FirmwareVersion and MachineName (read top level `Attributes`, or `Data.Data`)."""
    assert probe.connected
    f = probe.wait_frame(lambda fr: fr.direction == "in" and fr.kind == "attributes", timeout=10, since=0)
    assert f is not None, "C-02: no sdcp/attributes frame after GET_ATTR (Cmd 1)"
    attrs = f.data.get("Attributes")
    where = "Attributes"
    if not isinstance(attrs, dict):
        attrs, where = ((f.data.get("Data") or {}).get("Data") or {}), "Data.Data"
    probe.note("attributes.location", where)
    probe.note("attributes", attrs)
    assert attrs.get("MainboardID"), "C-02: attributes carry no MainboardID (every request is addressed with it)"
    assert f.topic.endswith("/" + str(attrs["MainboardID"])), f"C-02: topic {f.topic!r} is not sdcp/attributes/<MainboardID>"
    assert attrs.get("FirmwareVersion"), "C-02: no FirmwareVersion"
    assert attrs.get("MachineName") or attrs.get("Name"), "C-02: no MachineName/Name"


def test_c03_response_matches_request_and_carries_ack_0(probe):
    """C-03: a request is answered on `sdcp/response/<MainboardID>` with its RequestID echoed (a trailing \\x01 is allowed)
    and `Ack` 0 where the client reads it: Data.Result, else Data.Ack, else Data.Data.Ack (conflicts are noted)."""
    reply = probe.request(0, {})
    assert reply is not None, "C-03: no frame echoed the RequestID of GET_STATUS (Cmd 0)"
    raw_rid = reply.frame.data["Data"]["RequestID"]
    probe.note("response.topic", reply.frame.topic)
    probe.note("response.request_id_suffix", repr(raw_rid[32:]) if len(raw_rid) > 32 else "")
    probe.note("response.ack_path", reply.ack_path)
    assert reply.frame.kind == "response", f"C-03: answered on {reply.frame.topic!r}, not sdcp/response/<id>"
    assert reply.ack_path, f"C-03: no Ack where the client looks: {reply.frame.data}"
    assert reply.ack == 0
    assert reply.frame.data["Data"].get("Cmd") == 0, "C-03: the response does not echo Cmd"


def test_c04_status_frame_carries_every_field_the_client_reads(probe):
    """C-04: Cmd 0 brings an `sdcp/status/<MainboardID>` frame with `Status` at the top level holding CurrentStatus (list of
    ints), PrintInfo (Status int, Filename, TaskId, Progress, CurrentLayer, TotalLayer, CurrentTicks, TotalTicks,
    PrintSpeedPct, ErrorNumber), temperatures, CurrentFanSpeed (ModelFan/AuxiliaryFan/BoxFan) and LightStatus."""
    mark = probe.mark()
    probe.send(0, {})
    f = probe.wait_frame(lambda fr: fr.direction == "in" and fr.kind == "status", timeout=10, since=mark, unscaled=True)
    assert f is not None, "C-04: no sdcp/status/<id> frame within 10 s of GET_STATUS (Cmd 0)"
    probe.note("status.topic", f.topic)
    probe.note("status.at_top_level", isinstance(f.data.get("Status"), dict))
    probe.note("status.frame_keys", sorted(f.data))
    assert isinstance(f.data.get("Status"), dict), "C-04: Status is not at the top level of the frame (the client reads it there)"
    s = f.data["Status"]
    probe.note("status.keys", sorted(s))
    probe.note("status.sample", s)
    codes = s.get("CurrentStatus")
    assert isinstance(codes, list) and all(isinstance(c, int) for c in codes), f"C-04: CurrentStatus {codes!r}"
    pi = s.get("PrintInfo")
    assert isinstance(pi, dict), "C-04: no PrintInfo"
    assert isinstance(pi.get("Status"), int), f"C-04: PrintInfo.Status {pi.get('Status')!r}"
    missing_pi = [k for k in ("Filename", "TaskId", "Progress", "CurrentLayer", "TotalLayer", "CurrentTicks", "TotalTicks",
                              "PrintSpeedPct", "ErrorNumber") if k not in pi]
    probe.note("status.PrintInfo.missing", missing_pi)
    assert not missing_pi, f"C-04: PrintInfo lacks {missing_pi}"
    assert isinstance(pi["ErrorNumber"], int), "C-04: ErrorNumber is not an int (alarms map it)"
    temps = {k: s.get(k) for k in ("TempOfNozzle", "TempTargetNozzle", "TempOfHotbed", "TempTargetHotbed", "TempOfBox",
                                   "TempTargetBox")}
    probe.note("status.temperatures", temps)
    for k in ("TempOfNozzle", "TempTargetNozzle", "TempOfHotbed", "TempTargetHotbed"):
        assert isinstance(temps[k], (int, float)), f"C-04: {k} = {temps[k]!r}"
    fans = s.get("CurrentFanSpeed")
    assert isinstance(fans, dict) and all(isinstance(fans.get(k), int) for k in ("ModelFan", "AuxiliaryFan", "BoxFan")), \
        f"C-04: CurrentFanSpeed {fans!r}"
    light = s.get("LightStatus")
    assert isinstance(light, dict) and "SecondLight" in light, f"C-04: LightStatus {light!r}"
    rgb = light.get("RgbLight")
    probe.note("status.RgbLight_reported", rgb is not None)
    assert rgb is None or (isinstance(rgb, list) and len(rgb) == 3), f"C-04: RgbLight {rgb!r}"
    probe.note("status.coordinates", s.get("CurrenCoord", s.get("CurrentCoord")))


def test_c05_an_idle_printer_reads_as_not_printing(probe):
    """C-05: idle = CurrentStatus [0] with a PrintInfo.Status the client maps to standby/complete/cancelled, never to an
    active state (an active reading keeps the queue off the printer)."""
    s = _idle(probe)
    code = print_code(s)
    probe.note("idle.CurrentStatus", current_codes(s))
    probe.note("idle.PrintInfo.Status", code)
    assert code in _PRINT_INFO_STATE, f"C-05: idle PrintInfo.Status {code} is not a code the client knows"
    assert derive_print_state(current_codes(s), code, None) not in _ACTIVE


def test_c06_the_client_reads_the_live_status_like_the_raw_frame(probe, elegoo_client):
    """C-06: ElegooCentauriClient, connected alongside the probe, reads the state, temperatures, fans and light that the raw
    frame it parsed says (end-to-end check of the client's parsing against this firmware), and the state the probe sees."""
    assert elegoo_client.connected, "C-06: the client did not connect"
    assert elegoo_client.state.mainboard_id == probe.mainboard_id
    s = probe.status()
    expected = derive_print_state(current_codes(s), print_code(s), None)
    elegoo_client.request_status_update()
    got = threading.Event()
    deadline = time.monotonic() + probe.s(10) + 1
    while time.monotonic() < deadline and not got.wait(0.05):
        if elegoo_client.state.print_state == expected:
            got.set()
    st = elegoo_client.state
    raw = st.raw.get("Status") if isinstance(st.raw, dict) else None
    assert isinstance(raw, dict), f"C-06: the client kept no raw status frame: {st.raw!r}"
    assert st.print_state == expected, f"C-06: client says {st.print_state!r}, the frame means {expected!r}"
    assert abs(st.temperatures.get("bed_target", -1) - float(raw["TempTargetHotbed"])) < 0.5
    assert abs(st.temperatures.get("nozzle", -1) - float(raw["TempOfNozzle"])) < 0.5
    fans = raw["CurrentFanSpeed"]
    assert (st.fan_model, st.fan_aux, st.fan_box) == (fans["ModelFan"], fans["AuxiliaryFan"], fans["BoxFan"])
    assert st.chamber_light == bool(raw["LightStatus"]["SecondLight"])


def test_c07_a_second_connection_is_accepted(probe):
    """C-07: the printer serves two WebSocket clients at once (Themis plus a slicer or the vendor app); each gets its own
    answers. Also notes whether answers to one client are broadcast to the other."""
    other = SdcpProbe(probe.host, probe.port, scale=probe.scale)
    try:
        other.connect()
    except Exception as exc:
        pytest.fail(f"C-07: a second connection was refused: {exc!r}")
    try:
        other.mainboard_id = probe.mainboard_id
        mark = probe.mark()
        reply = other.request(0, {})
        assert reply is not None and reply.ack == 0, "C-07: the second connection gets no answers"
        rid = reply.frame.data["Data"]["RequestID"].rstrip("\x01")
        probe.observe(1)
        seen = any(f.direction == "in" and isinstance(f.data.get("Data"), dict)
                   and str(f.data["Data"].get("RequestID", "")).rstrip("\x01") == rid for f in probe.since(mark))
        probe.note("connections.responses_broadcast", seen)
        assert probe.request(0, {}) is not None, "C-07: the first connection stopped answering"
    finally:
        other.close()


def test_c08_the_camera_streams_mjpeg_after_cmd_386(probe):
    """C-08: Cmd 386 {Enable: 1} answers with Data.VideoUrl; that URL serves `multipart/x-mixed-replace` JPEG frames;
    {Enable: 0} is acked. Notes whether port 3031 was listening before the stream was enabled (the client probes it
    when Cmd 386 goes unanswered)."""
    was_open = probe.tcp_open(3031)
    probe.note("camera.3031_open_before_enable", was_open)
    reply = probe.request(386, {"Enable": 1})
    try:
        assert reply is not None, "C-08: Cmd 386 was not answered (the client then falls back to http://<ip>:3031/video)"
        url = reply.payload.get("VideoUrl")
        probe.note("camera.ack", reply.ack)
        probe.note("camera.VideoUrl", url)
        assert reply.ack == 0 and url, f"C-08: no VideoUrl in {reply.frame.data}"
        if not str(url).startswith("http"):
            url = f"http://{url}"
        with httpx.stream("GET", url, timeout=10.0) as resp:
            ctype = resp.headers.get("content-type", "")
            probe.note("camera.content_type", ctype)
            assert resp.status_code == 200, f"C-08: {url} answered {resp.status_code}"
            assert ctype.startswith("multipart/x-mixed-replace"), f"C-08: {url} is {ctype!r}, not an MJPEG stream"
            got = b""
            for chunk in resp.iter_bytes():
                got += chunk
                if b"\xff\xd8" in got or len(got) > 256_000:
                    break
            assert b"\xff\xd8" in got, "C-08: no JPEG frame in the first 256 KB of the stream"
    finally:
        if not was_open:                 # leave a stream someone else (Themis, the Elegoo app) was watching alone
            off = probe.request(386, {"Enable": 0})
            probe.note("camera.disable_ack", off.ack if off else None)


# ================================================================================================================== writes

def test_c10_commands_that_cannot_apply_are_refused_with_a_code(probe, require_write):
    """C-10: pause, resume and stop on an idle printer are refused with a non-zero Ack (the client raises CommandRejected
    with the code), not ignored and not answered on a different channel."""
    _idle(probe)
    for cmd, what in ((129, "pause"), (131, "resume"), (130, "stop")):
        reply = probe.request(cmd, {})
        probe.note(f"idle.{what}", None if reply is None else
                   {"ack": reply.ack, "topic": reply.frame.topic, "payload": reply.payload})
        assert reply is not None, f"C-10: {what} on an idle printer was never answered"
        assert reply.ack not in (None, 0), f"C-10: {what} on an idle printer was accepted (Ack {reply.ack})"


def test_c11_starting_a_missing_file_is_refused_as_not_found(probe, require_write):
    """C-11: START_PRINT (Cmd 128) of a file that does not exist answers Ack 2, the spec's "file not found" that the client
    words as `the file was not found on the printer`."""
    _idle(probe)
    name = f"/local/themis-contract-missing-{int(time.time())}.gcode"
    reply = probe.request(128, {"Filename": name, "StartLayer": 0, "Calibration_switch": 0, "PrintPlatformType": 4,
                                "Tlp_Switch": 0})
    probe.note("start_missing", None if reply is None else {"ack": reply.ack, "payload": reply.payload})
    assert reply is not None, "C-11: never answered"
    assert reply.ack == NOT_FOUND, (f"C-11: Ack {reply.ack}; the client's reason table says {NOT_FOUND} = "
                                    f"{_START_ACK_REASONS[NOT_FOUND]!r} — update _START_ACK_REASONS and the virtual printer")
    assert print_code(probe.status()) not in ACTIVE_CODES, "C-11: a print started anyway"


def test_c12_deleting_a_missing_file_is_refused(probe, require_write):
    """C-12: DELETE_FILE (Cmd 259) of a file that does not exist answers a non-zero Ack (the client reports the refusal)."""
    reply = probe.request(259, {"FileList": [f"/local/themis-contract-missing-{int(time.time())}.gcode"], "FolderList": []})
    probe.note("delete_missing", None if reply is None else {"ack": reply.ack, "payload": reply.payload})
    assert reply is not None and reply.ack not in (None, 0)


def test_c13_an_unknown_command_does_not_drop_the_link(probe, require_write):
    """C-13: an unknown Cmd is answered (any Ack, or on sdcp/error) or ignored, and the connection keeps working."""
    reply = probe.request(65000, {}, timeout=5)
    probe.note("unknown_cmd", None if reply is None else {"ack": reply.ack, "topic": reply.frame.topic})
    assert probe.request(0, {}) is not None, "C-13: the printer stopped answering after an unknown command"


def test_c14_chunked_upload_lands_the_whole_file(probe, require_write):
    """C-14: a 2.5 MiB file sent as 1 MiB multipart chunks to http://<ip>:3030/uploadFile/upload (TotalSize, Uuid, Offset,
    Check 1, whole-file S-File-MD5) is accepted chunk by chunk and listed with its full size; deleting it is acked."""
    name = _name("upload")
    data = (b"; themis contract upload test - safe to delete\n" * 60_000)[: 5 * (1 << 19)]
    responses = probe.upload(name, data)
    try:
        probe.note("upload.chunk_responses", [r.text[:200] for r in responses])
        assert len(responses) == 3, "C-14: expected three chunks"
        assert all(upload_ok(r) for r in responses), "C-14: a chunk was not accepted (`success: true` / code 000000)"
        listed = _list_local(probe)
        entry = listed.get(name)
        assert entry is not None, f"C-14: {name} not listed after the upload"
        assert int(entry.get("FileSize") or -1) == len(data), f"C-14: listed size {entry.get('FileSize')} != {len(data)}"
    finally:
        ack = _delete(probe, name)
    assert ack == 0, f"C-14: deleting the uploaded file answered Ack {ack}"
    assert name not in _list_local(probe)


def test_c15_an_upload_with_the_wrong_md5_is_refused(probe, require_write):
    """C-15: with `Check: 1`, an upload whose S-File-MD5 does not match is refused at its last chunk and leaves no file."""
    name = _name("badmd5")
    data = b"; themis contract md5 test - safe to delete\n" * 100
    responses = probe.upload(name, data, md5=hashlib.md5(b"something else").hexdigest())
    left = name in _list_local(probe)
    probe.note("upload.bad_md5", {"response": responses[-1].text[:200], "file_left_behind": left})
    if left:
        _delete(probe, name)
    assert not upload_ok(responses[-1]), "C-15: the printer accepted a file whose MD5 does not match"
    assert not left, "C-15: a file failing its MD5 check was kept"


def test_c16_an_interrupted_upload(probe, require_write):
    """C-16 (observation): after the first of three chunks, is a partial file listed? The client deletes the partial file
    after a failed upload; this shows whether there is one to delete."""
    name = _name("partial")
    data = b"x" * (5 * (1 << 19))
    first = probe.upload(name, data, stop_after=1)
    left = name in _list_local(probe)
    probe.note("upload.partial_listed", left)
    if left:
        assert _delete(probe, name) == 0, "C-16: the partial file could not be deleted"
    assert upload_ok(first[0]), "C-16: the first chunk was refused"


def test_c17_the_chamber_light_follows_cmd_403_and_keeps_the_accent(probe, require_write):
    """C-17: Cmd 403 {LightStatus: {SecondLight, RgbLight}} switches the light and the status follows; sending the reported
    RgbLight back keeps the accent colour."""
    s = _idle(probe)
    light = s["LightStatus"]
    was, rgb = bool(light["SecondLight"]), light.get("RgbLight")
    payload = {"SecondLight": not was, **({"RgbLight": rgb} if rgb is not None else {})}
    try:
        assert _ack(probe, 403, {"LightStatus": payload}, "light") == 0
        after = probe.wait_status(lambda st: bool((st.get("LightStatus") or {}).get("SecondLight")) == (not was), timeout=10)
        assert after is not None, "C-17: the status never showed the light switched"
        if rgb is not None:
            assert after["LightStatus"].get("RgbLight") == rgb, "C-17: the accent changed although it was sent back"
    finally:
        probe.request(403, {"LightStatus": {"SecondLight": was, **({"RgbLight": rgb} if rgb is not None else {})}})


def test_c18_light_without_rgb_resets_the_accent(probe, require_write):
    """C-18: the virtual printer (and the docs) say a LightStatus without RgbLight resets the accent to [0, 0, 0]; the client
    always echoes the reported accent because of it. Checks that this is what the firmware does."""
    s = _idle(probe)
    light = s["LightStatus"]
    was, rgb = bool(light["SecondLight"]), light.get("RgbLight")
    if rgb is None:
        pytest.skip("this firmware never reports RgbLight")
    if rgb == [0, 0, 0]:
        pytest.skip("the accent is already off; set an accent colour on the printer to see a reset")
    try:
        assert _ack(probe, 403, {"LightStatus": {"SecondLight": was}}, "light") == 0
        after = probe.wait_status(lambda st: (st.get("LightStatus") or {}).get("RgbLight", rgb) != rgb, timeout=5)
        probe.note("light.rgb_after_omitting_it", None if after is None else after["LightStatus"].get("RgbLight"))
        assert after is not None and after["LightStatus"].get("RgbLight") == [0, 0, 0], \
            "C-18: omitting RgbLight did not reset the accent — the virtual printer's assumption is wrong"
    finally:
        probe.request(403, {"LightStatus": {"SecondLight": was, "RgbLight": rgb}})


def test_c19_one_fan_can_be_set_without_the_others(probe, require_write):
    """C-19: Cmd 403 {TargetFanSpeed: {BoxFan: n}} changes that fan only; CurrentFanSpeed follows (the client sends only the
    fans that change)."""
    s = _idle(probe)
    fans = dict(s["CurrentFanSpeed"])
    target = 30 if fans["BoxFan"] != 30 else 40
    try:
        assert _ack(probe, 403, {"TargetFanSpeed": {"BoxFan": target}}, "fan") == 0
        after = probe.wait_status(lambda st: (st.get("CurrentFanSpeed") or {}).get("BoxFan") == target, timeout=10)
        probe.note("fans.after_box_only", None if after is None else after["CurrentFanSpeed"])
        assert after is not None, "C-19: CurrentFanSpeed.BoxFan never showed the new speed"
        assert after["CurrentFanSpeed"]["ModelFan"] == fans["ModelFan"], "C-19: setting BoxFan changed ModelFan"
        assert after["CurrentFanSpeed"]["AuxiliaryFan"] == fans["AuxiliaryFan"], "C-19: setting BoxFan changed AuxiliaryFan"
    finally:
        probe.request(403, {"TargetFanSpeed": {"BoxFan": fans["BoxFan"]}})


# ================================================================================================================== motion

def _settle_motion(probe: SdcpProbe, mark: int, timeout: float) -> None:
    """After an acked move: give the printer a moment to report it is busy (homing can still read idle right after the
    ack), then wait until it reads idle again, so the next command doesn't land mid-move."""
    busy = probe.wait_status(lambda st: current_codes(st) not in ([0], []), timeout=5, poll=0.5, since=mark)
    idle = probe.wait_status(lambda st: current_codes(st) in ([0], []), timeout=timeout, poll=1.0, since=probe.mark())
    assert idle is not None, f"C-2x: the printer did not read idle within {timeout:.0f} s of the move"
    if busy is None:
        probe.observe(3)                 # never reported busy: don't race a move the status doesn't show


def _coords(status: dict) -> list[float] | None:
    c = status.get("CurrenCoord")
    try:
        xyz = [float(v) for v in str(c).split(",")]
    except ValueError:
        return None
    return xyz if len(xyz) == 3 else None


def test_c20_homing_all_and_single_axes_is_acked(probe, require_motion):
    """C-20: Cmd 402 {Axis: "XYZ"} homes (Ack 0); single-axis {Axis: "X"|"Y"|"Z"} is acked too (home_axes relies on it).
    Notes the status codes seen while homing."""
    _idle(probe)
    start = probe.mark()
    for axis in ("XYZ", "X", "Y", "Z"):
        mark = probe.mark()
        ack = _ack(probe, 402, {"Axis": axis}, f"home {axis}")
        probe.note(f"home.{axis}.ack", ack)
        assert ack == 0, f"C-20: homing {axis} answered Ack {ack}"
        _settle_motion(probe, mark, timeout=180)
    probe.note("home.timeline", _timeline(probe, start))


def test_c21_jogging_each_axis_is_acked_and_moves(probe, require_motion):
    """C-21: Cmd 401 {Axis, Step} jogs X, Y and Z by a few mm away from the end it homed to, and back (both Ack 0). When the
    status reports coordinates (CurrenCoord "x,y,z"), the move is checked against them."""
    _idle(probe)
    mark = probe.mark()
    assert _ack(probe, 402, {"Axis": "XYZ"}, "home XYZ") == 0
    _settle_motion(probe, mark, timeout=180)
    for axis, size in (("Z", 1.0), ("X", 5.0), ("Y", 5.0)):
        idx = "XYZ".index(axis)
        before = _coords(probe.status())
        step = size if before is None or before[idx] < 50 else -size        # away from the endstop it homed to
        mark = probe.mark()
        ack = _ack(probe, 401, {"Axis": axis, "Step": step}, f"jog {axis}")
        probe.note(f"jog.{axis}.ack", {"step": step, "ack": ack})
        assert ack == 0, f"C-21: jog {axis} {step:+} answered Ack {ack}"
        _settle_motion(probe, mark, timeout=30)
        after = _coords(probe.status())
        probe.note(f"jog.{axis}.coords", [before, after])
        mark = probe.mark()
        back = _ack(probe, 401, {"Axis": axis, "Step": -step}, f"jog {axis} back")
        probe.note(f"jog.{axis}.back_ack", back)
        _settle_motion(probe, mark, timeout=30)
        assert back == 0, f"C-21: jogging {axis} back answered Ack {back}"
        if before is not None and after is not None:
            assert abs((after[idx] - before[idx]) - step) < 0.5, f"C-21: jog {axis} {step:+} moved {after[idx] - before[idx]}"


def _cold(probe: SdcpProbe, *keys: str) -> dict:
    """Idle with these setpoints at 0 (the tests turn them off afterwards, which would undo a target someone set)."""
    s = _idle(probe)
    hot = {k: s.get(k) for k in keys if float(s.get(k) or 0) != 0}
    if hot:
        pytest.skip(f"setpoints already on {hot}; turn them off first (the test sets them back to 0)")
    return s


def test_c22_bed_setpoint_follows_temp_target_hotbed(probe, require_motion):
    """C-22: Cmd 403 {TempTargetHotbed: 40} (an int) sets the bed target and the status shows it; 0 turns it off again."""
    _cold(probe, "TempTargetHotbed")
    try:
        assert _ack(probe, 403, {"TempTargetHotbed": 40}, "bed 40") == 0
        on = probe.wait_status(lambda st: round(float(st.get("TempTargetHotbed", -1))) == 40, timeout=10)
        assert on is not None, "C-22: TempTargetHotbed never showed 40"
    finally:
        assert _ack(probe, 403, {"TempTargetHotbed": 0}, "bed off") == 0
    assert probe.wait_status(lambda st: round(float(st.get("TempTargetHotbed", -1))) == 0, timeout=10) is not None


def test_c23_nozzle_and_chamber_setpoints(probe, require_motion):
    """C-23 (observation, for BIZ-425): are TempTargetNozzle / TempTargetBox accepted the same way? The client leaves these
    flags off until this shows they work. Each is set briefly and turned off again (checked)."""
    _cold(probe, "TempTargetNozzle", "TempTargetBox")
    for key, value in (("TempTargetNozzle", 50), ("TempTargetBox", 30)):
        try:
            reply = probe.request(403, {key: value})
            seen = probe.wait_status(lambda st, k=key, v=value: round(float(st.get(k, -1))) == v, timeout=10)
            probe.note(f"setpoint.{key}", {"ack": reply.ack if reply else None, "status_followed": seen is not None})
        finally:
            probe.request(403, {key: 0})
        off = probe.wait_status(lambda st, k=key: round(float(st.get(k, -1))) == 0, timeout=10)
        assert off is not None, f"C-23: {key} did not go back to 0 — turn it off on the printer"


# =================================================================================================================== print

def _print_file(probe: SdcpProbe, tag: str, seconds: int) -> tuple[str, bool]:
    """The file to print: THEMIS_VERIFY_ELEGOO_PRINT_FILE (already on the printer, relative to /local/) or a freshly
    uploaded dwell-only file. Returns (name, uploaded_by_us)."""
    existing = os.environ.get("THEMIS_VERIFY_ELEGOO_PRINT_FILE")
    if existing:
        return existing.lstrip("/").removeprefix("local/"), False
    name = _name(tag)
    assert all(upload_ok(r) for r in probe.upload(name, _dwell_gcode(seconds))), "upload of the sacrificial print failed"
    return name, True


def _start(probe: SdcpProbe, name: str, calibrate: bool = False) -> int:
    return _ack(probe, 128, {"Filename": f"/local/{name}", "StartLayer": 0, "Calibration_switch": 1 if calibrate else 0,
                             "PrintPlatformType": 4, "Tlp_Switch": 0}, "start")


def test_c30_a_print_runs_to_completion(probe, require_write, require_print):
    """C-30: START_PRINT with the client's payload (/local/ path, StartLayer 0, Calibration_switch 0, PrintPlatformType 4,
    Tlp_Switch 0) is acked and the print runs. While it runs the printer never reads as idle, Filename/TaskId are filled,
    and it ends on a complete frame (PrintInfo.Status 9) that the client maps to complete. The task then appears in
    the print history (Cmd 320)."""
    _idle(probe)
    name, ours = _print_file(probe, "complete", 20)
    mark = probe.mark()
    try:
        ack = _start(probe, name)
        probe.note("print.start_ack", ack)
        assert ack == 0, f"C-30: START_PRINT answered Ack {ack} ({_START_ACK_REASONS.get(ack, 'unknown code')})"
        running = probe.wait_status(lambda st: print_code(st) in ACTIVE_CODES, timeout=60)
        assert running is not None, "C-30: the print never showed an active state"
        task_id = running["PrintInfo"].get("TaskId")
        probe.note("print.running_sample", running["PrintInfo"])
        timeout = float(os.environ.get("THEMIS_VERIFY_ELEGOO_PRINT_TIMEOUT") or 900)
        done = probe.wait_status(lambda st: print_code(st) not in ACTIVE_CODES, timeout=timeout)
        assert done is not None, f"C-30: still printing after {timeout:.0f} s"
        probe.observe(30)                                   # what follows the end (does it fall back to standby?)
        probe.status()
        timeline = _timeline(probe, mark)
        first_active = next((i for i, (_t, _c, pi) in enumerate(timeline) if pi in ACTIVE_CODES), 0)
        states = _client_states(timeline[first_active:])       # from the start on: an earlier "complete" doesn't count
        probe.note("print.timeline", timeline)
        probe.note("print.client_states", states)
        probe.note("print.end_frame", {"CurrentStatus": current_codes(done), "PrintInfo": done.get("PrintInfo")})
        assert running["PrintInfo"].get("Filename"), "C-30: PrintInfo.Filename empty while printing"
        assert task_id, "C-30: PrintInfo.TaskId empty while printing"
        assert print_code(done) == COMPLETE_CODE, f"C-30: the print ended on PrintInfo.Status {print_code(done)}, not 9"
        assert "complete" in states, f"C-30: the client never saw the print complete: {states}"
        assert "standby" not in states[:states.index("complete")], \
            f"C-30: the printer read as idle mid-print (the queue would send another job): {states}"
        history = probe.request(320, {})
        ids = (history.payload.get("HistoryData") or []) if history else []
        probe.note("print.history_has_task", task_id in ids)
        assert task_id in ids, "C-30: the finished task is not in the print history (Cmd 320)"
    finally:
        _stop_if_running(probe)
        if ours:
            _delete(probe, name)


def test_c31_pause_resume_stop_and_busy(probe, require_write, require_print):
    """C-31: on a running print, a second START_PRINT is refused as busy (Ack 1); pause (129) reaches PrintInfo.Status 6,
    resume (131) returns to printing, stop (130) is acked and shows a cancelled code (8 or 14) before standby — the
    client latches that cancel; a printer that went straight to standby would make a cancel look like a completion."""
    _idle(probe)
    name, ours = _print_file(probe, "pause", 240)
    try:
        assert _start(probe, name) == 0
        assert probe.wait_status(lambda st: print_code(st) == PRINTING_CODE, timeout=120) is not None, \
            "C-31: never reached PrintInfo.Status 13 (printing)"
        busy = _start(probe, name)
        probe.note("print.start_while_busy_ack", busy)
        assert busy == BUSY, f"C-31: START_PRINT while printing answered Ack {busy}; the client words {BUSY} as busy"

        mark = probe.mark()
        assert _ack(probe, 129, {}, "pause") == 0
        assert probe.wait_status(lambda st: print_code(st) == PAUSED_CODE, timeout=120, since=mark) is not None, \
            "C-31: never reached PrintInfo.Status 6 (paused)"
        probe.note("pause.timeline", _timeline(probe, mark))

        mark = probe.mark()
        assert _ack(probe, 131, {}, "resume") == 0
        assert probe.wait_status(lambda st: print_code(st) == PRINTING_CODE, timeout=120, since=mark) is not None, \
            "C-31: did not return to printing after resume"
        probe.note("resume.timeline", _timeline(probe, mark))

        mark = probe.mark()
        stopped_at = time.monotonic()
        assert _ack(probe, 130, {}, "stop") == 0
        ended = probe.wait_status(lambda st: print_code(st) in CANCELLED_CODES or print_code(st) == 0, timeout=180, since=mark)
        probe.note("stop.seconds_to_end", None if ended is None else round(time.monotonic() - stopped_at, 1))
        probe.observe(15)                                   # what follows: stays cancelled, or drops to standby?
        probe.status()
        timeline = _timeline(probe, mark)
        probe.note("stop.timeline", timeline)
        codes = [pi for _t, _c, pi in timeline]
        assert any(c in CANCELLED_CODES for c in codes), \
            f"C-31: no cancelled code (8/14) between stop and standby: {codes} — a cancel would be recorded as complete"
        assert "complete" not in _client_states(timeline), "C-31: the client would read this stop as a completion"
    finally:
        _stop_if_running(probe)
        if ours:
            _delete(probe, name)


def test_c32_a_stop_during_bed_calibration_is_acked_and_deferred(probe, require_write, require_motion, require_print):
    """C-32: with Calibration_switch 1 the print starts with bed calibration (PrintInfo.Status 20). A stop sent then is
    acked (Ack 0) and takes effect when calibration ends: the print ends cancelled (8/14, as C-31) without printing.
    Real levelling heats the bed and probes it, so this also needs the motion tier."""
    _idle(probe)
    name, ours = _print_file(probe, "calibrate", 240)
    try:
        mark = probe.mark()
        assert _start(probe, name, calibrate=True) == 0
        if probe.wait_status(lambda st: print_code(st) == LEVELING_CODE, timeout=120, since=mark) is None:
            probe.note("calibration.timeline", _timeline(probe, mark))
            pytest.fail("C-32: never saw PrintInfo.Status 20 (bed calibration) after a start with Calibration_switch 1")
        mark = probe.mark()
        stopped_at = time.monotonic()
        ack = _ack(probe, 130, {}, "stop during calibration")
        probe.note("calibration.stop_ack", ack)
        assert ack == 0, f"C-32: stop during calibration answered Ack {ack}"
        end = probe.wait_status(lambda st: print_code(st) not in ACTIVE_CODES, timeout=600, since=mark)
        timeline = _timeline(probe, mark)
        probe.note("calibration.timeline", timeline)
        probe.note("calibration.seconds_until_stopped", None if end is None else round(time.monotonic() - stopped_at, 1))
        assert end is not None, "C-32: the printer never stopped after calibration"
        codes = [pi for _t, _c, pi in timeline]
        assert PRINTING_CODE not in codes, f"C-32: the print went on to print after an acked stop: {codes}"
        assert any(c in CANCELLED_CODES for c in codes), \
            f"C-32: no cancelled code (8/14) after the deferred stop: {codes} — a cancel would be recorded as complete"
    finally:
        _stop_if_running(probe)
        probe.request(403, {"TempTargetHotbed": 0})
        probe.request(403, {"TempTargetNozzle": 0})
        if ours:
            _delete(probe, name)


# ==================================================================================================================== slow

def test_c40_an_idle_link_stays_open_and_status_cadence(probe, require_slow):
    """C-40: with no requests for 130 s (longer than the client's 125 s staleness limit), the link stays open. Notes how
    often the printer pushes status on its own — the client sends GET_STATUS every 50 s so it never relies on that."""
    mark = probe.mark()
    probe.observe(130)
    pushes = [round(f.t, 1) for f in probe.since(mark) if f.direction == "in" and status_of(f) is not None]
    probe.note("idle.unsolicited_status_times", pushes)
    assert probe.connected, "C-40: the printer closed an idle connection"
    assert probe.request(0, {}) is not None, "C-40: the link is open but no longer answers"


def test_c41_the_camera_stream_without_a_ping(probe, require_slow):
    """C-41 (observation): how long an enabled MJPEG stream lasts without another Cmd 386 (the docs say 60 s; the camera
    route pings every 45 s because of it)."""
    reply = probe.request(386, {"Enable": 1})
    url = reply.payload.get("VideoUrl") if reply else None
    if not url:
        pytest.skip("Cmd 386 gave no VideoUrl (see C-08)")
    started = time.monotonic()
    ended_after = None
    try:
        with httpx.stream("GET", url if str(url).startswith("http") else f"http://{url}", timeout=15.0) as resp:
            for _ in resp.iter_bytes():
                if time.monotonic() - started > 120:
                    break
            ended_after = round(time.monotonic() - started, 1)
    except httpx.HTTPError as exc:
        ended_after = f"{round(time.monotonic() - started, 1)} ({type(exc).__name__})"
    finally:
        probe.request(386, {"Enable": 0})
    probe.note("camera.stream_lasted_s", ended_after)
