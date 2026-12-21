"""Snapmaker U1 — Moonraker contract suite.

Every assumption `SnapmakerExtendedClient` (its Moonraker transport, `app/plugins/_protocols/moonraker/client.py`) and the virtual
printer (`tests/virtual_printers/fake_moonraker.py`) make about the printer, checked against a real U1 at the wire level with an
independent probe (`moonraker_probe.py`). Each test names the assumption it checks (U-xx, listed in README.md). A failure means the
printer differs from what Themis assumes: the printed observations and the capture files are the evidence for fixing the client and
the virtual printer together.

Tiers (each runs on its own; later ones assume the earlier ones passed):
  read-only (default)            connect, JSON-RPC queries, subscription, camera, HTTP reads
  THEMIS_VERIFY_ALLOW_WRITE=1    refused commands, harmless G-code, uploads/deletes of its own sacrificial files
  THEMIS_VERIFY_ALLOW_MOTION=1   homing, jogging, bed and nozzle setpoints (back to 0), tool changes — printer idle, bed clear
  THEMIS_VERIFY_ALLOW_PRINT=1    (+ WRITE) uploads and runs a dwell-only print (no heat, no moves); with MOTION too, pauses,
                                 resumes and cancels one (the U1's PAUSE/CANCEL macros may park the toolhead) — plate clear
  THEMIS_VERIFY_SLOW=1           a multi-minute idle-link observation

Each run writes `captures/u1-<time>.jsonl` (every message, both directions, minus the once-a-second proc stats) and
`u1-<time>-findings.json` (what each test observed). Run with
`python protocol_verification/run_u1.py <printer-ip> [--api-key KEY] [--write --motion --print --slow]`.
"""
from __future__ import annotations

import os
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
import websocket
from pydantic import ValidationError

from app.plugins._protocols.moonraker.client import NORM_STATE, SCRIPT_TIMEOUT, STALE_TIMEOUT
from app.plugins._protocols.moonraker.status import Heater, RpcResult
from app.plugins.snapmaker.client import SnapmakerExtendedClient, SnapmakerStatus, _trays_from_task_config, is_u1
from protocol_verification.moonraker_probe import MoonrakerProbe, error_message

EXTRUDERS = ("extruder", "extruder1", "extruder2", "extruder3")
REQUIRED = ("configfile", "print_stats", "webhooks", "display_status", "heater_bed", "toolhead", "gcode_move",
            "print_task_config", *EXTRUDERS)
ACTIVE = ("printing", "paused")
WRONG_KEY = "themis-contract-wrong-key"


def _dwell_gcode(seconds: int) -> bytes:
    """A print that does nothing physical: comments and G4 dwells only (no heating, no moves). Klipper's G4 takes P<ms>."""
    body = "; themis U1 contract test - safe to delete. No heating, no moves: dwell only.\n"
    return (body + "G4 P2000\n" * max(1, seconds // 2)).encode()


def _name(tag: str) -> str:
    return f"themis-contract-{tag}-{int(time.time())}.gcode"


def _ok(resp: httpx.Response) -> bool:
    """A 2xx that is not a refusal: a U1 refuses a start with HTTP 200 and `{"result": {"state": "error"}}`."""
    if not 200 <= resp.status_code < 300:
        return False
    try:
        result = resp.json().get("result")
    except (ValueError, AttributeError):
        return True
    return not (isinstance(result, dict) and result.get("state") == "error")


# ---------------------------------------------------------------------------------------------------------------- fixtures

def _capture_paths() -> tuple[Path | None, Path | None]:
    if os.environ.get("THEMIS_VERIFY_CAPTURE") == "0":
        return None, None
    base = Path(os.environ.get("THEMIS_VERIFY_CAPTURE_DIR") or Path(__file__).parent / "captures")
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return base / f"u1-{stamp}.jsonl", base / f"u1-{stamp}-findings.json"


def _client_objects(objects: list) -> dict:
    """The exact object set `SnapmakerExtendedClient` subscribes to once it has seen `printer.objects.list`."""
    c = SnapmakerExtendedClient(ip_address="192.0.2.1")
    c._apply_object_list(objects)            # no socket: it only computes the optional objects
    return c._subscribe_objects()


@pytest.fixture(scope="module")
def probe(moonraker_cfg):
    capture, findings = _capture_paths()
    p = MoonrakerProbe(moonraker_cfg["url"], moonraker_cfg["api_key"], capture=capture, findings=findings)
    if capture:
        print(f"\nMoonraker capture: {capture}\nfindings:          {findings}")
    try:
        p.connect()
    except Exception as exc:
        pytest.fail(f"U-01: could not open {p.ws_url}: {exc!r}")
    listing = p.rpc("printer.objects.list")
    objects = (listing.result or {}).get("objects") if listing and listing.ok and isinstance(listing.result, dict) else None
    if not isinstance(objects, list):
        pytest.fail(f"U-06: printer.objects.list gave no object list: {listing and listing.message.data}")
    p.subscribe(_client_objects(objects))
    yield p
    p.write_findings()
    p.close()


@pytest.fixture(scope="module")
def u1_client(moonraker_cfg):
    u = urlparse(moonraker_cfg["url"])
    c = SnapmakerExtendedClient(ip_address=u.hostname or "", port=u.port or 7125, api_key=moonraker_cfg["api_key"])
    c.connect()
    deadline = time.time() + 20
    while not (c.connected and c.state.trays and c.state.model) and time.time() < deadline:
        time.sleep(0.05)
    if not (c.connected and c.state.trays):
        c.disconnect()
        pytest.fail(f"SnapmakerExtendedClient never connected with tool data in 20 s ({c.connection_problem()})")
    yield c
    c.disconnect()


def _until(probe: MoonrakerProbe, pred, timeout: float) -> bool:
    """Poll something that is not the probe's status (the client's state) for up to `timeout` (scaled) seconds."""
    deadline = time.monotonic() + probe.s(timeout)
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return bool(pred())


def _state(probe: MoonrakerProbe) -> str:
    return str(probe.get("print_stats", "state", ""))


def _idle(probe: MoonrakerProbe) -> None:
    if _state(probe) in ACTIVE:
        pytest.skip(f"printer is not idle (print_stats.state {_state(probe)!r})")


def _alive(probe: MoonrakerProbe, what: str) -> None:
    reply = probe.rpc("server.info")
    assert probe.connected and reply is not None and reply.ok, f"{what}: the WebSocket stopped answering"


def _files(probe: MoonrakerProbe) -> dict[str, dict]:
    r = probe.http_get("/server/files/directory", path="gcodes", extended="true")
    assert _ok(r), f"GET /server/files/directory: {r.status_code} {error_message(r)}"
    return {f["filename"]: f for f in r.json()["result"]["files"]}


def _delete(probe: MoonrakerProbe, name: str) -> int:
    return probe.http_delete(f"/server/files/gcodes/{name}").status_code


def _cancel_if_running(probe: MoonrakerProbe) -> None:
    if _state(probe) in ACTIVE:
        probe.http_post("/printer/print/cancel")
        probe.wait_status(lambda s: s["print_stats"]["state"] not in ACTIVE, timeout=300)


# ----------------------------------------------------------------------------------------------------------------- read-only

def test_u01_the_websocket_speaks_json_rpc_2_with_the_request_id(probe):
    """U-01: `ws://<ip>:7125/websocket` (the key in `X-Api-Key`); replies are JSON-RPC 2.0 carrying the request's integer id."""
    reply = probe.rpc("server.info")
    assert reply is not None, "U-01: no reply to server.info within 10 s"
    probe.note("u01.reply_keys", sorted(reply.message.data))
    assert reply.message.data.get("jsonrpc") == "2.0"
    assert isinstance(reply.message.data.get("id"), int) and reply.ok and isinstance(reply.result, dict)


def test_u02_a_wrong_api_key_is_refused_at_the_handshake(probe):
    """U-02: the client reports `auth_failed` on a 401/403 handshake. A Moonraker that trusts this network accepts any key."""
    try:
        ws = probe.open_socket(api_key=WRONG_KEY)
    except websocket.WebSocketBadStatusException as exc:
        probe.note("u02.wrong_key_status", exc.status_code)
        assert exc.status_code in (401, 403), f"U-02: a wrong key was refused with {exc.status_code}, not 401/403"
        return
    ws.close()
    probe.note("u02.wrong_key_status", "accepted (this network is trusted)")
    pytest.skip("Moonraker accepted a wrong key: it trusts this network, so the client's auth-failure path cannot trigger here")


def test_u03_server_info_reports_klippy_ready_and_the_moonraker_version(probe):
    """U-03: `server.info` → `klippy_state` (the client's `klippy_ready`), `moonraker_version`."""
    reply = probe.rpc("server.info")
    assert reply is not None and reply.ok
    r = reply.result
    probe.note("u03.server_info", {k: r.get(k) for k in ("klippy_state", "klippy_connected", "moonraker_version")})
    assert r.get("klippy_state") == "ready", f"U-03: Klipper is {r.get('klippy_state')!r}; the suite needs it ready"
    assert isinstance(r.get("moonraker_version"), str)


def test_u04_printer_info_carries_state_message_hostname_and_klipper_version(probe):
    """U-04: the client recognises the `printer.info` reply by `state_message` and a state in startup/ready/shutdown/error, and
    takes `hostname` and `software_version` (the Klipper version, shown until `machine.system_info` names the firmware)."""
    reply = probe.rpc("printer.info")
    assert reply is not None and reply.ok
    r = reply.result
    probe.note("u04.printer_info", {k: r.get(k) for k in ("state", "state_message", "hostname", "software_version")})
    RpcResult.model_validate(r)
    assert r.get("state") in ("startup", "ready", "shutdown", "error") and isinstance(r.get("state_message"), str)
    assert isinstance(r.get("hostname"), str) and r["hostname"] and isinstance(r.get("software_version"), str)


def test_u05_machine_system_info_names_a_snapmaker_u1_with_serial_and_firmware(probe):
    """U-05: `machine.system_info.system_info.product_info` names the U1 (`is_u1`), its serial and firmware version."""
    reply = probe.rpc("machine.system_info")
    assert reply is not None and reply.ok
    info = (reply.result or {}).get("system_info") or {}
    product = info.get("product_info")
    probe.note("u05.product_info", product)
    assert isinstance(product, dict), "U-05: no product_info: the model, serial and firmware stay unknown"
    assert is_u1(info, None), "U-05: product_info does not name a Snapmaker U1 (discovery falls back to print_task_config)"
    assert str(product.get("serial_number") or "").strip() and str(product.get("firmware_version") or "").strip()


def test_u06_the_object_list_has_the_u1_objects_the_client_subscribes_to(probe):
    """U-06: `printer.objects.list` includes four extruders and `print_task_config`; notes the optional hardware the client picks up
    (filament sensors, a chamber sensor) and every fan object (BIZ-434: the client assumes no controllable part fan)."""
    reply = probe.rpc("printer.objects.list")
    assert reply is not None and reply.ok
    objects = reply.result["objects"]
    chosen = _client_objects(objects)
    probe.note("u06.sensors", [o for o in objects if o.startswith(("filament_switch_sensor ", "filament_motion_sensor "))])
    probe.note("u06.chamber_candidates", [o for o in objects if o.split(" ")[0] in ("temperature_sensor", "heater_generic",
                                                                                     "temperature_fan")])
    probe.note("u06.client_optional", sorted(k for k in chosen if " " in k))
    probe.note("u06.fans", [o for o in objects if o == "fan" or o.split(" ")[0] in ("fan_generic", "heater_fan", "controller_fan",
                                                                                     "temperature_fan", "output_pin")])
    probe.note("u06.extruders", sorted(o for o in objects if o.startswith("extruder")))
    probe.note("u06.exclude_object", "exclude_object" in objects)
    missing = [o for o in REQUIRED if o not in objects]
    assert not missing, f"U-06: the printer has no {missing}"


def test_u07_the_subscription_returns_every_object_in_the_shapes_the_client_decodes(probe):
    """U-07: `printer.objects.subscribe` answers with a status for every subscribed object the printer has, and each decodes with
    the client's own models without dropping a field (a dropped field is a reading Themis silently loses)."""
    st = probe.status
    missing = [o for o in REQUIRED if o not in st]
    assert not missing, f"U-07: the subscription returned no {missing}"
    try:
        SnapmakerStatus.model_validate(st)
        for name in (*EXTRUDERS, *(k for k in st if k.split(" ")[0] in ("temperature_sensor", "heater_generic", "temperature_fan"))):
            Heater.model_validate(st[name])
    except ValidationError as exc:
        pytest.fail(f"U-07: the client would drop fields: {exc}")
    ps, th, gm, cfg = st["print_stats"], st["toolhead"], st["gcode_move"], st["print_task_config"]
    probe.note("u07.print_stats", {k: ps.get(k) for k in ("state", "filename", "filament_used", "total_duration", "info")})
    probe.note("u07.toolhead", {k: th.get(k) for k in ("extruder", "homed_axes", "position")})
    assert ps.get("state") in NORM_STATE, f"U-07: print_stats.state {ps.get('state')!r} has no mapping"
    assert 0.0 <= float(st["display_status"].get("progress") or 0.0) <= 1.0
    assert th.get("extruder") in EXTRUDERS and set(str(th.get("homed_axes") or "").lower()) <= set("xyz")
    assert float(gm.get("speed_factor") or 0) > 0
    for key in ("filament_exist", "filament_type", "filament_vendor", "filament_sub_type", "filament_color_rgba"):
        assert isinstance(cfg.get(key), list) and len(cfg[key]) == 4, f"U-07: print_task_config.{key} = {cfg.get(key)!r}"
    macros = sorted(k for k in st["configfile"]["settings"] if k.startswith("gcode_macro t") and k[13:].isdigit())
    probe.note("u07.tool_macros", macros)
    assert not {f"gcode_macro t{i}" for i in range(4)} & set(macros), "U-07: T0..T3 are macros, not native commands"


def test_u08_status_updates_carry_only_the_changed_keys_of_subscribed_objects(probe):
    """U-08: `notify_status_update` params are `[diff, eventtime]`: only subscribed objects, only the keys that changed (the client
    merges them; a full object each time would be harmless, a missing key would freeze a reading)."""
    mark = probe.mark()
    probe.wait_message(lambda m: m.method == "notify_status_update", timeout=15, since=mark)
    probe.observe(3)
    updates = probe.notifications("notify_status_update", mark)
    assert updates, "U-08: no status update in 15 s (temperatures usually change every second)"
    params = updates[0].data["params"]
    assert isinstance(params, list) and isinstance(params[0], dict) and isinstance(params[1], (int, float))
    names = {n for u in updates for n in u.data["params"][0]}
    probe.note("u08.updated_objects", sorted(names))
    assert names <= set(probe.status), f"U-08: updates for unsubscribed objects {names - set(probe.status)}"
    partial = [n for u in updates for n, v in u.data["params"][0].items() if len(v) < len(probe.status.get(n) or {})]
    assert partial, "U-08: every update carried whole objects, not diffs"


def test_u09_moonraker_pushes_traffic_every_second(probe):
    """U-09: the client drops a link with nothing for STALE_TIMEOUT (75 s), relying on Moonraker's once-a-second
    `notify_proc_stat_update`."""
    mark = probe.mark()
    probe.observe(10)
    stats = probe.notifications("notify_proc_stat_update", mark)
    incoming = [m.t for m in probe.since(mark) if m.direction == "in"]
    gaps = [b - a for a, b in zip(incoming, incoming[1:], strict=False)]
    probe.note("u09.proc_stat_in_10s", len(stats))
    probe.note("u09.longest_gap_s", round(max(gaps), 2) if gaps else None)
    assert len(stats) >= 3, f"U-09: {len(stats)} notify_proc_stat_update in 10 s"


def test_u10_an_unknown_method_gets_an_error_reply_and_the_link_stays_up(probe):
    """U-10: an error reply carries the request id and `error.code` (the client logs and ignores it, e.g. no webcam component)."""
    reply = probe.rpc("themis.contract.no_such_method")
    assert reply is not None, "U-10: no reply to an unknown method"
    probe.note("u10.error", reply.error)
    assert not reply.ok and isinstance((reply.error or {}).get("code"), int)
    _alive(probe, "U-10")


def test_u11_a_second_websocket_is_accepted_alongside(probe):
    """U-11: Themis connects alongside the screen and any Fluidd/Mainsail tab; a second session must not drop the first."""
    import json
    ws = probe.open_socket()
    try:
        ws.send(json.dumps({"jsonrpc": "2.0", "method": "server.info", "id": 99001}))
        deadline = time.monotonic() + 10
        answered = False
        while time.monotonic() < deadline and not answered:
            answered = json.loads(ws.recv()).get("id") == 99001
        assert answered, "U-11: the second session never answered"
    finally:
        ws.close()
    _alive(probe, "U-11 (first session)")


def test_u12_http_reads_agree_with_the_websocket_and_need_the_key(probe):
    """U-12: `GET /printer/objects/query` (topology, the HTTP checks) sees the same state; with a key set, a request without it
    is refused."""
    r = probe.http_get("/printer/objects/query", print_stats="", webhooks="")
    assert _ok(r), f"U-12: {r.status_code} {error_message(r)}"
    http_state = r.json()["result"]["status"]
    assert http_state["webhooks"]["state"] == probe.get("webhooks", "state")
    assert http_state["print_stats"]["state"] == _state(probe)
    if not probe.api_key:
        return
    bare = httpx.get(f"{probe.url}/printer/objects/query", params={"webhooks": ""}, timeout=15)
    probe.note("u12.without_key_status", bare.status_code)
    if _ok(bare):
        wrong = httpx.get(f"{probe.url}/printer/objects/query", params={"webhooks": ""}, headers={"X-Api-Key": WRONG_KEY}, timeout=15)
        assert _ok(wrong), f"U-12: no key is accepted but a wrong one answers {wrong.status_code}"
        pytest.skip("Moonraker trusts this network: requests need no key from here")
    assert bare.status_code in (401, 403), f"U-12: a request without the key answered {bare.status_code}"


def test_u13_the_camera_urls_the_client_uses_serve_mjpeg_and_jpeg(probe, u1_client):
    """U-13: the client's stream URL (an advertised MJPEG webcam, else `http://<ip>/webcam/stream.mjpg`) serves
    multipart/x-mixed-replace; its snapshot URL, when advertised, a JPEG."""
    reply = probe.rpc("server.webcams.list")
    cams = (reply.result or {}).get("webcams") if reply and reply.ok and isinstance(reply.result, dict) else None
    probe.note("u13.webcams", [{k: c.get(k) for k in ("name", "service", "enabled", "stream_url", "snapshot_url")}
                               for c in cams or [] if isinstance(c, dict)] if cams is not None else (reply and reply.error))
    url = u1_client.camera_mjpeg_url
    assert url, "U-13: the client has no camera URL"
    with httpx.stream("GET", url, headers=u1_client._camera_headers(url), timeout=10) as r:
        probe.note("u13.stream", {"url": url, "status": r.status_code, "type": r.headers.get("content-type")})
        assert r.status_code == 200 and r.headers.get("content-type", "").startswith("multipart/x-mixed-replace")
    snap = u1_client._snapshot_url
    if snap:
        s = httpx.get(snap, headers=u1_client._camera_headers(snap), timeout=10)
        probe.note("u13.snapshot", {"url": snap, "status": s.status_code, "type": s.headers.get("content-type")})
        assert s.status_code == 200 and s.content[:2] == b"\xff\xd8", "U-13: the snapshot URL is not a JPEG"


def test_u14_the_client_reads_the_same_printer_as_the_probe(probe, u1_client):
    """U-14: `SnapmakerExtendedClient` on its own connection agrees with the raw data, and dropped no payload field."""
    c = u1_client
    assert c.connected and c.connection_problem() is None, f"U-14: client not connected ({c.connection_problem()})"
    sysinfo = (probe.rpc("machine.system_info").result or {}).get("system_info") or {}
    product = sysinfo.get("product_info") or {}
    klipper = (probe.rpc("printer.info").result or {}).get("software_version")
    assert c.state.serial == (str(product.get("serial_number") or "").strip() or None)
    assert c.state.firmware == (str(product.get("firmware_version") or "").strip() or klipper)
    assert c.state.trays == _trays_from_task_config(probe.status["print_task_config"])
    assert c.state.print_state == _state(probe)
    for i, name in enumerate(EXTRUDERS):
        assert c.state.extruder_targets[i] == float(probe.get(name, "target", 0.0))
        assert abs(c.state.extruder_temps[i] - float(probe.get(name, "temperature", 0.0))) < 3.0
    probe.note("u14.client", {"model": c.state.model, "serial": c.state.serial, "firmware": c.state.firmware,
                              "trays": [(t["slot"], t["type"], t["color"]) for t in c.state.trays]})
    assert not c._payload_warnings._seen, f"U-14: the client dropped payload fields: {sorted(c._payload_warnings._seen)}"


# --------------------------------------------------------------------------------------------------------------------- write

def test_u20_upload_list_download_and_delete_round_trip(probe, u1_client, require_write):
    """U-20: the client's multipart upload (root gcodes) lands in the gcodes root with its size, downloads byte for byte, deletes,
    and a second delete fails (the client's `delete_file` treats any error as a failure; the code is noted)."""
    name, body = _name("files"), _dwell_gcode(2)
    r = probe.upload(name, body)
    try:
        probe.note("u20.upload", {"status": r.status_code, "body": r.json() if _ok(r) else error_message(r)})
        assert _ok(r), f"U-20: upload refused: {r.status_code}"
        listed = _files(probe)
        assert name in listed and listed[name]["size"] == len(body)
        assert any(f.name == name for f in u1_client.list_files("/")), "U-20: the client's listing does not show it"
        assert u1_client.download_file(name) == body
    finally:
        first = _delete(probe, name)
    assert first == 200 and name not in _files(probe)
    again = _delete(probe, name)
    probe.note("u20.second_delete_status", again)
    assert not 200 <= again < 300, f"U-20: deleting a deleted file answered {again}"


def test_u21_print_controls_while_idle_change_nothing(probe, require_write, require_motion):
    """U-21: pause/resume/cancel reaching an idle printer (a race with Themis's view) leave it idle; the replies are noted.
    Motion tier: the U1's PAUSE/RESUME/CANCEL_PRINT macros may park or move a homed head (and CANCEL_PRINT turns heaters off)."""
    _idle(probe)
    before = _state(probe)
    codes, paused = {}, {}
    for path in ("/printer/print/pause", "/printer/print/resume", "/printer/print/cancel"):
        r = probe.http_post(path)
        codes[path.rsplit("/", 1)[1]] = (r.status_code, error_message(r) if not _ok(r) else "ok")
        q = probe.http_get("/printer/objects/query", pause_resume="is_paused").json()
        paused[path.rsplit("/", 1)[1]] = q["result"]["status"].get("pause_resume", {}).get("is_paused")
    probe.note("u21.idle_replies", codes)
    probe.note("u21.is_paused", paused)
    # Klipper's pause_resume follows the command even with nothing printing (the virtual U1 models it)
    assert paused == {"pause": True, "resume": False, "cancel": False}, f"U-21: pause_resume.is_paused went {paused}"
    probe.observe(2)
    assert _state(probe) not in ACTIVE, f"U-21: an idle printer went {_state(probe)!r}"
    assert _state(probe) == before, f"U-21: print_stats.state went {before!r} -> {_state(probe)!r}"
    _alive(probe, "U-21")


def test_u22_a_gcode_error_is_a_400_and_aborts_the_rest_of_the_script(probe, require_write):
    """U-22: `/printer/gcode/script` answers a G-code error with 400 + Klipper's message, and runs nothing after it — the jog
    relies on it (it resends G90 when its script fails). An unknown heater is a real error (an unknown *command* is not: Klipper
    only answers `// Unknown command`, which is noted)."""
    _idle(probe)
    try:
        assert _ok(probe.gcode("G90")) and probe.wait_status(lambda s: s["gcode_move"]["absolute_coordinates"] is True, timeout=5)
        unknown = probe.gcode("THEMIS_CONTRACT_NO_SUCH_COMMAND")
        probe.note("u22.unknown_command", (unknown.status_code, error_message(unknown)))
        r = probe.gcode("G90\nSET_HEATER_TEMPERATURE HEATER=themis_contract_no_such_heater TARGET=0\nG91")
        probe.note("u22.error", (r.status_code, error_message(r)))
        assert r.status_code == 400, f"U-22: a G-code error answered {r.status_code}"
        probe.observe(1)
        assert probe.get("gcode_move", "absolute_coordinates") is True, "U-22: the G91 after the error ran"
        _alive(probe, "U-22")
    finally:
        probe.gcode("G90")


def test_u23_starting_a_missing_file_is_refused(probe, require_write):
    """U-23: `POST /printer/print/start` of a file that isn't there fails (the client reports it), and nothing starts."""
    _idle(probe)
    r = probe.http_post("/printer/print/start", filename=_name("missing"))
    probe.note("u23.missing_start", (r.status_code, error_message(r)))
    assert not _ok(r), "U-23: a start of a missing file was accepted"
    probe.observe(2)
    assert _state(probe) not in ACTIVE


# -------------------------------------------------------------------------------------------------------------------- motion

def _home(probe: MoonrakerProbe) -> None:
    if probe.get("toolhead", "homed_axes", "") != "xyz":
        r = probe.gcode("G28")
        assert _ok(r), f"G28 refused: {r.status_code} {error_message(r)}"
    assert probe.wait_status(lambda s: s["toolhead"]["homed_axes"] == "xyz", timeout=60), "homed_axes never became xyz"


def test_u30_homing_sets_homed_axes_and_reports_the_position(probe, u1_client, require_motion):
    """U-30: the client's home waits for the whole G28 (77 s on a U1: a script can't be interrupted, so a shorter timeout would
    report a failure while the printer homes) and succeeds; then `toolhead.homed_axes` is "xyz" (the console's homed flags) and `toolhead.position` is reported."""
    _idle(probe)
    started = time.monotonic()
    assert u1_client.home(), f"U-30: the client saw a failure after {time.monotonic() - started:.0f} s"
    assert probe.wait_status(lambda s: s["toolhead"]["homed_axes"] == "xyz", timeout=60), "homed_axes never became xyz"
    pos = probe.get("toolhead", "position")
    probe.note("u30.home", {"seconds": round(time.monotonic() - started, 1), "position": pos,
                            "axis_min": probe.get("toolhead", "axis_minimum"), "axis_max": probe.get("toolhead", "axis_maximum")})
    assert isinstance(pos, list) and len(pos) >= 3
    # a U1 homes Z with the probe over the bed centre and stays there at Z=10: not parked away from the bed (the virtual U1 models it)
    assert abs(pos[0] - 135.5) < 5 and abs(pos[1] - 136.2) < 5 and abs(pos[2] - 10.0) < 0.5, f"U-30: G28 ended at {pos}"
    # the U1's travel limits (the virtual U1 models them: a jog past them is refused)
    limits = (probe.get("toolhead", "axis_minimum")[:3], probe.get("toolhead", "axis_maximum")[:3])
    assert limits == ([0.0, 0.0, -6.0], [271.0, 335.0, 275.0]), f"U-30: axis limits {limits}"


def test_u31_a_jog_is_relative_and_a_refused_jog_leaves_absolute_mode(probe, u1_client, require_motion):
    """U-31: the client's jog (`G91 / G1 X<d> / G90` in one script) moves X by d; a move past the axis limit is refused (400),
    the client resends G90, and the printer is back in absolute mode with X where it was."""
    _idle(probe)
    _home(probe)
    x0, hi = float(probe.get("toolhead", "position")[0]), float((probe.get("toolhead", "axis_maximum") or [0])[0])
    d = 10.0 if x0 + 10.0 <= hi else -10.0
    assert u1_client.jog("X", d), "U-31: the jog was refused"
    assert probe.wait_status(lambda s: abs(s["toolhead"]["position"][0] - (x0 + d)) < 0.01, timeout=30), \
        f"U-31: X went {x0} -> {probe.get('toolhead', 'position')}, expected {x0 + d}"
    assert u1_client.jog("X", -d), "U-31: the jog back was refused"
    assert probe.wait_status(lambda s: abs(s["toolhead"]["position"][0] - x0) < 0.01, timeout=30)
    assert u1_client.jog("X", -10000) is False, "U-31: a 10 m move was accepted"
    probe.observe(1)
    assert probe.get("gcode_move", "absolute_coordinates") is True, "U-31: left in relative mode after a refused jog"
    assert abs(float(probe.get("toolhead", "position")[0]) - x0) < 0.01


def test_u32_the_bed_setpoint_is_m140(probe, u1_client, require_motion):
    """U-32: `M140 S40` sets `heater_bed.target` to 40 and `M140 S0` back (only the setpoint is waited for)."""
    _idle(probe)
    if probe.get("heater_bed", "target") != 0.0:
        pytest.skip("the bed already has a setpoint; this check only runs from 0 (and leaves it at 0)")
    try:
        assert u1_client.set_bed_temp(40)
        assert probe.wait_status(lambda s: s["heater_bed"]["target"] == 40.0, timeout=15), "U-32: heater_bed.target never 40"
    finally:
        u1_client.set_bed_temp(0)
    assert probe.wait_status(lambda s: s["heater_bed"]["target"] == 0.0, timeout=15)


def test_u33_each_nozzle_is_set_by_name(probe, u1_client, require_motion):
    """U-33: `SET_HEATER_TEMPERATURE HEATER=<extruderN>` sets that tool's target, every tool when none is named."""
    _idle(probe)
    if any(probe.get(n, "target") != 0.0 for n in EXTRUDERS):
        pytest.skip("a nozzle already has a setpoint; this check only runs from 0 (and leaves them at 0)")
    try:
        assert u1_client.set_nozzle_temp(40, tool=2)
        assert probe.wait_status(lambda s: s["extruder2"]["target"] == 40.0, timeout=15)
        assert [probe.get(n, "target") for n in EXTRUDERS] == [0.0, 0.0, 40.0, 0.0]
        assert u1_client.set_nozzle_temp(40)
        assert probe.wait_status(lambda s: all(s[n]["target"] == 40.0 for n in EXTRUDERS), timeout=15)
    finally:
        u1_client.set_nozzle_temp(0)
    assert probe.wait_status(lambda s: all(s[n]["target"] == 0.0 for n in EXTRUDERS), timeout=15)


def test_u34_tool_n_selects_extruder_n(probe, u1_client, require_motion):
    """U-34 (BIZ-434's T2-vs-T3 question): the native `T<n>` command makes `toolhead.extruder` the n-th extruder, as the client maps
    `extruderN` back to tool N. A tool change picks up a toolhead: bed clear. Ends on T0."""
    _idle(probe)
    _home(probe)
    seen = {}
    try:
        for n in (1, 2, 3, 0):
            started = time.monotonic()
            ok = u1_client.select_tool(n)
            probe.wait_status(lambda s, n=n: s["toolhead"]["extruder"] == EXTRUDERS[n], timeout=120)
            seen[f"T{n}"] = {"accepted": ok, "extruder": probe.get("toolhead", "extruder"),
                             "seconds": round(time.monotonic() - started, 1)}
    finally:
        probe.note("u34.tool_changes", seen)
        if probe.get("toolhead", "extruder") != "extruder":
            probe.gcode("T0")
    for n in (1, 2, 3, 0):
        assert seen[f"T{n}"]["accepted"], (f"U-34: T{n} failed after {seen[f'T{n}']['seconds']} s (the client waits up to "
                                           f"{SCRIPT_TIMEOUT} s; a macro that primes/retracts a cold nozzle is refused with 'Extrude below "
                                           f"minimum temp' — see the Klipper log)")
        assert seen[f"T{n}"]["extruder"] == EXTRUDERS[n], f"U-34: T{n} selected {seen[f'T{n}']['extruder']!r}"
    assert _until(probe, lambda: u1_client.state.active_extruder == 0, timeout=10)


# --------------------------------------------------------------------------------------------------------------------- print

def _print_timeout() -> float:
    return float(os.environ.get("THEMIS_VERIFY_U1_PRINT_TIMEOUT") or 600)


def test_u40_a_print_runs_to_completion(probe, u1_client, require_write, require_print):
    """U-40: the client's start (`POST /printer/print/start?filename=`) runs the file: `print_stats` goes printing (filename set,
    durations counting, progress 0..1) and then complete; the client sees printing then idle, and reports no usage for a file
    that extruded nothing."""
    _idle(probe)
    name = _name("print")
    assert _ok(probe.upload(name, _dwell_gcode(20)))
    mark = probe.mark()
    try:
        assert u1_client.start_print(name), "U-40: the start was refused"
        assert probe.wait_status(lambda s: s["print_stats"]["state"] == "printing" and s["print_stats"]["filename"] == name,
                                 timeout=60), f"U-40: never printing {name} (state {_state(probe)!r})"
        assert _until(probe, lambda: u1_client.is_printing, timeout=10)
        done = probe.wait_status(lambda s: s["print_stats"]["state"] in ("complete", "cancelled", "error"), timeout=_print_timeout())
        assert done and _state(probe) == "complete", f"U-40: ended {_state(probe)!r}: {probe.get('print_stats', 'message')!r}"
        states = []
        for m in probe.notifications("notify_status_update", mark):
            st = (m.data["params"][0].get("print_stats") or {}).get("state")
            if st and (not states or states[-1] != st):
                states.append(st)
        probe.note("u40.print", {"states": states, "print_duration": probe.get("print_stats", "print_duration"),
                                 "total_duration": probe.get("print_stats", "total_duration"),
                                 "filament_used": probe.get("print_stats", "filament_used"),
                                 "progress": probe.get("display_status", "progress")})
        assert states[-2:] == ["printing", "complete"], f"U-40: state sequence {states}"
        assert float(probe.get("print_stats", "total_duration") or 0) > 0
        assert _until(probe, lambda: u1_client.is_idle and u1_client.state.print_state == "complete", timeout=10)
        assert u1_client.print_usage() is None                   # nothing extruded: no usage, never a stale one
    finally:
        _cancel_if_running(probe)
        _delete(probe, name)


def test_u41_pause_resume_cancel_and_a_second_start_is_refused(probe, u1_client, require_write, require_print, require_motion):
    """U-41: while printing, a second start is refused; pause → paused, resume → printing, cancel → cancelled, each through the
    client's own call, and the client follows (cancelled = idle and failed). PAUSE/CANCEL macros may park the head: homed first."""
    _idle(probe)
    _home(probe)
    name = _name("pause")
    assert _ok(probe.upload(name, _dwell_gcode(300)))
    try:
        assert u1_client.start_print(name)
        assert probe.wait_status(lambda s: s["print_stats"]["state"] == "printing", timeout=60)
        second = probe.http_post("/printer/print/start", filename=name)
        probe.note("u41.second_start", (second.status_code, error_message(second)))
        assert not _ok(second), "U-41: a second start while printing was accepted"
        assert u1_client.start_print(name) is False, "U-41: the client took a refused start for a started job"
        cold = " (a PAUSE/RESUME/CANCEL macro that retracts a cold nozzle is refused: 'Extrude below minimum temp')"
        replies = {"pause": u1_client.pause_print()}
        assert probe.wait_status(lambda s: s["print_stats"]["state"] == "paused", timeout=120), "U-41: never paused" + cold
        assert _until(probe, lambda: u1_client.is_printing and u1_client.state.print_state == "paused", timeout=10)
        replies["resume"] = u1_client.resume_print()
        assert probe.wait_status(lambda s: s["print_stats"]["state"] == "printing", timeout=120), "U-41: never resumed" + cold
        replies["cancel"] = u1_client.stop_print()
        assert probe.wait_status(lambda s: s["print_stats"]["state"] == "cancelled", timeout=120), \
            f"U-41: cancel ended {_state(probe)!r}" + cold
        probe.note("u41.client_replies", replies)
        assert all(replies.values()), f"U-41: the client saw a failure for {replies} although the state followed"
        assert _until(probe, lambda: u1_client.is_idle and u1_client.state.print_state == "cancelled", timeout=10)
        # the U1's cancel drops the bed to Z=200 and turns the motors off (the virtual U1 models it): a jog must home again
        assert probe.wait_status(lambda s: s["toolhead"]["homed_axes"] == "", timeout=60), "U-41: still homed after the cancel"
        assert abs(float(probe.get("toolhead", "position")[2]) - 200.0) < 1, f"U-41: cancel left Z at {probe.get('toolhead', 'position')}"
    finally:
        _cancel_if_running(probe)
        _delete(probe, name)


# ---------------------------------------------------------------------------------------------------------------------- slow

def test_u50_an_idle_link_stays_open_past_the_stale_timeout(probe, u1_client, require_slow):
    """U-50: over STALE_TIMEOUT + 15 s idle, the link stays open (websocket pings answered), traffic never pauses for
    STALE_TIMEOUT, and the client stays connected without a stale-link reconnect."""
    mark, received = probe.mark(), u1_client._messages_received
    probe.observe(STALE_TIMEOUT + 15)
    incoming = [m.t for m in probe.since(mark) if m.direction == "in"]
    gaps = [b - a for a, b in zip(incoming, incoming[1:], strict=False)]
    probe.note("u50.idle", {"messages": len(incoming), "longest_gap_s": round(max(gaps), 2) if gaps else None})
    assert probe.connected and gaps and max(gaps) < STALE_TIMEOUT
    assert u1_client.connected and u1_client._messages_received > received
