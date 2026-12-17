"""Bambu Lab (P1/X1/A1) — MQTT contract suite, over the LAN or over Bambu's cloud.

Every assumption `BambuMQTTClient` (`app/plugins/bambu/client.py`) and the virtual printer (`tests/virtual_printers/
fake_bambu_mqtt.py`) make about the printer's MQTT, checked against a real printer at the wire level with an independent probe
(`bambu_probe.py`). The same checks run over either transport (THEMIS_VERIFY_BAMBU_TRANSPORT):

  lan    the printer's own broker (`<ip>:8883`, `bblp` + access code) — what Themis uses today
  cloud  Bambu's broker (`u_<uid>` + account token) — same topics, and the question is whether the payloads are the same

Each test names the assumption it checks (B-xx, listed in README.md). Assertions are kept to what the client depends on; what
Themis does not depend on yet (request echoes, report cadence, the cloud device list) is recorded as an observation in the
findings file, so a LAN run and a cloud run can be compared side by side. A failure means the printer differs from what Themis
assumes: the printed observations and the capture files are the evidence for fixing the client and the virtual printer together.

Tiers (each runs on its own; later ones assume the earlier ones passed):
  read-only (default)            connect, pushall, version, a wrong-credential and a second-session connect
  THEMIS_VERIFY_ALLOW_WRITE=1    chamber light (restored), pause/resume/stop on an idle printer, a no-op G-code, an unknown command
  THEMIS_VERIFY_ALLOW_MOTION=1   bed setpoint to 40 °C and back, part fan on and off — printer idle, bed clear
  THEMIS_VERIFY_ALLOW_PRINT=1    (+ WRITE) a dwell-only print (meant to neither heat nor move; the firmware may still run its own
                                 start routine, which the run shows) started with the client's own payload, run to the end. With
                                 MOTION too, a second one paused, resumed and stopped (pause/stop may park the head). LAN uploads
                                 over FTPS; the cloud has no file transfer, so there it needs THEMIS_VERIFY_BAMBU_PRINT_FILE (a file
                                 already on the printer: a REAL print, which also needs MOTION, and only B-40 runs it) — plate clear
  THEMIS_VERIFY_SLOW=1           a multi-minute idle-link observation

Each run writes `captures/bambu-<transport>-<time>.jsonl` (every message, both directions) and `...-findings.json`. Run with
`python protocol_verification/run_bambu.py lan <ip> --serial S --access-code C [--write --motion --print --slow]` or
`python protocol_verification/run_bambu.py cloud --serial S --login EMAIL [...]`.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.plugins._protocols.payload import PayloadWarnings, decode_payload
from app.plugins.bambu.client import BambuMQTTClient, _is_tray_id
from app.plugins.bambu.status import BambuReport
from app.services.abstract_printer_client import StartPrintOptions
from protocol_verification.bambu_probe import BambuProbe

KNOWN_STATES = ("IDLE", "RUNNING", "PAUSE", "FINISH", "FAILED")           # the client's gcode_state map
ACTIVE = ("RUNNING", "PAUSE", "PREPARE", "SLICING")                       # a job is on the printer
TERMINAL = ("FINISH", "FAILED", "IDLE")
CLIENT_FIELDS = ("gcode_state", "stg_cur", "mc_percent", "mc_remaining_time", "layer_num", "total_layer_num", "nozzle_temper",
                 "bed_temper", "cooling_fan_speed", "big_fan1_speed", "big_fan2_speed", "nozzle_diameter", "hms")
WRONG_PASSWORD = "themis-contract-wrong"


def _name(tag: str) -> str:
    return f"themis-contract-{tag}-{int(time.time())}.gcode.3mf"


def dwell_3mf(seconds: int) -> bytes:
    """A print archive meant to do nothing physical: plate 1 is comments and G4 dwells only (no heating, no moves), with the
    `.md5` Bambu Studio writes next to it. The printer may still refuse it for missing slicer metadata: B-40 then reports
    `print_error`/HMS, and THEMIS_VERIFY_BAMBU_PRINT_FILE prints a real sliced file instead."""
    gcode = ("; themis Bambu contract test - safe to delete. No heating, no moves: dwell only.\n"
             + "G4 P2000\n" * max(1, seconds // 2)).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/'
                   'package/2006/content-types"><Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing'
                   '-3dmodel+xml"/><Default Extension="gcode" ContentType="text/x.gcode"/></Types>')
        z.writestr("3D/3dmodel.model", '<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xmlns="http://schemas.'
                   'microsoft.com/3dmanufacturing/core/2015/02"><resources/><build/></model>')
        z.writestr("Metadata/plate_1.gcode", gcode)
        z.writestr("Metadata/plate_1.gcode.md5", hashlib.md5(gcode).hexdigest().upper())
    return buf.getvalue()


def client_payloads(action, serial: str, **kwargs: Any) -> list[dict]:
    """What `BambuMQTTClient` would publish for `action(client)` — the suite sends exactly that, so a check exercises the client's
    real payload, not a copy of it."""
    c = BambuMQTTClient(ip_address="192.0.2.1", serial_number=serial, access_code="unused", **kwargs)
    sent: list[dict] = []

    class _Capture:
        def publish(self, topic, payload, qos=0):
            assert topic == f"device/{serial}/request", topic
            sent.append(json.loads(payload))

    c._client = _Capture()  # pyright: ignore[reportAttributeAccessIssue] -- stands in for the paho client: records, never sends
    action(c)
    return sent


def fed_client(probe: BambuProbe, since: int = 0) -> BambuMQTTClient:
    """A fresh client that has decoded every report the probe received (in order), with no socket of its own."""
    c = BambuMQTTClient(ip_address="192.0.2.1", serial_number=probe.serial, access_code="unused")
    for m in probe.reports(since):
        c._handle_message(m.data)
    return c


def _decode_drops(body: dict) -> list[str]:
    """The fields `BambuReport` would drop from a `print` body (each is a reading Themis silently loses)."""
    dropped: list[str] = []

    class _Rec(PayloadWarnings):
        def warn(self, printer, field, value, reason):
            dropped.append(f"{field}={value!r} ({reason})")

    decode_payload(BambuReport, {"print": body}, printer="contract", warnings=_Rec(__import__("logging").getLogger("x")),
                   drop_item_on=_is_tray_id)
    return dropped


def _echo(probe: BambuProbe, mark: int, command: str, timeout: float = 5.0) -> dict | None:
    """The printer's echo of `command` after `mark` (any section), as the body dict; None when it sent none."""
    m = probe.wait_message(lambda m: m.direction == "in" and m.command == command, timeout, since=mark)
    return {k: v for k, v in m.body().items() if k in ("command", "sequence_id", "result", "reason", "err_code")} if m else None


def _send(probe: BambuProbe, payloads: list[dict]) -> int:
    mark = probe.mark()
    for p in payloads:
        probe.publish(p)
    return mark


def _state(probe: BambuProbe) -> str:
    return str(probe.get("gcode_state") or "")


def _idle(probe: BambuProbe) -> None:
    if _state(probe) in ACTIVE:
        pytest.skip(f"printer is not idle (gcode_state {_state(probe)!r})")


def _alive(probe: BambuProbe, what: str) -> None:
    if not probe.connected:
        probe.note(f"{what}.dropped_link", probe.disconnects[-3:])
        probe.reconnect()
        pytest.fail(f"{what}: the printer dropped the MQTT link (reconnected for the next check)")
    assert probe.request("info", "get_version", timeout=15) is not None, f"{what}: the printer stopped answering"


# ---------------------------------------------------------------------------------------------------------------- fixtures

def _capture_paths(transport: str) -> tuple[Path | None, Path | None]:
    if os.environ.get("THEMIS_VERIFY_CAPTURE") == "0":
        return None, None
    base = Path(os.environ.get("THEMIS_VERIFY_CAPTURE_DIR") or Path(__file__).parent / "captures")
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return base / f"bambu-{transport}-{stamp}.jsonl", base / f"bambu-{transport}-{stamp}-findings.json"


@pytest.fixture(scope="module")
def probe(bambu_contract_cfg):
    cfg = bambu_contract_cfg
    capture, findings = _capture_paths(cfg["transport"])
    p = BambuProbe(cfg["host"], cfg["serial"], cfg["username"], cfg["password"], port=cfg["port"], tls=cfg["tls"],
                   transport=cfg["transport"], capture=capture, findings=findings)
    if capture:
        print(f"\nBambu {cfg['transport']} capture: {capture}\nfindings:            {findings}")
    try:
        p.connect()
    except Exception as exc:
        pytest.fail(f"B-01: could not connect to {cfg['host']}:{cfg['port']} as {cfg['username']}: {exc!r}")
    if p.pushall(timeout=20) is None:
        p.close()
        pytest.fail("B-03: no full report (print.push_status with gcode_state) within 20 s of a pushall")
    yield p
    p.write_findings()
    p.close()


@pytest.fixture(scope="module")
def files_client(bambu_contract_cfg):
    """LAN only: the client itself, for FTPS upload/delete of the print tier's file (no MQTT connection)."""
    cfg = bambu_contract_cfg
    if cfg["transport"] != "lan":
        return None
    return BambuMQTTClient(ip_address=cfg["host"], serial_number=cfg["serial"], access_code=cfg["access_code"])


# ----------------------------------------------------------------------------------------------------------------- read-only

def test_b01_connect_with_the_transports_credentials_and_subscribe_to_the_report_topic(probe):
    """B-01: CONNACK 0 for the transport's credentials (LAN `bblp` + access code; cloud `u_<uid>` + token, TLS verified) and the
    `device/<serial>/report` subscription granted (a SUBACK of 0x80 means this account/serial may not read it)."""
    probe.note("b01.connack", probe.connack_rc)
    probe.note("b01.suback_qos", probe.suback_qos)
    assert probe.connack_rc == 0
    assert probe.suback_qos and all(q in (0, 1, 2) for q in probe.suback_qos), \
        f"B-01: the report subscription was refused ({probe.suback_qos}); wrong serial, or not bound to this account"


def test_b02_wrong_credentials_are_refused_at_connect(probe):
    """B-02: a wrong password is refused with CONNACK 4/5 (or the connection is closed) — the client's 'check the access code'
    warning path. Never accepted. LAN only: a wrong token against Bambu's production broker risks an account lockout."""
    if probe.transport == "cloud":
        pytest.skip("not sent to Bambu's cloud broker (unknown lockout behaviour)")
    out = probe.try_connect(probe.username, WRONG_PASSWORD)
    probe.note("b02.wrong_password", out)
    assert out["rc"] != 0, "B-02: a wrong password was accepted"
    assert out["rc"] in (4, 5) or out["dropped"] or out["error"], f"B-02: unexpected outcome {out}"


def test_b03_pushall_returns_a_full_report_with_every_field_the_client_reads(probe):
    """B-03: `pushing.pushall` → a `print` report with `command: push_status` carrying every field `BambuMQTTClient` reads, each
    decoding with the client's own model (`BambuReport`) without a dropped field. Notes the full key set, so a LAN and a cloud
    run can be diffed."""
    full = probe.pushall(timeout=20)
    assert full is not None, "B-03: no full report within 20 s"
    body = full.body()
    probe.note("b03.print_keys", sorted(body))
    probe.note("b03.values", {k: body.get(k) for k in (*CLIENT_FIELDS, "subtask_name", "chamber_temper", "print_error",
                                                        "wifi_signal", "lights_report", "upgrade_state")})
    probe.note("b03.other_sections", sorted({m.section() for m in probe.reports()} - {"print"}))
    missing = [k for k in CLIENT_FIELDS if k not in body]
    assert not missing, f"B-03: the full report has no {missing}"
    assert "ams" in body or "vt_tray" in body, "B-03: neither `ams` nor `vt_tray`: the client would see no filament at all"
    dropped = _decode_drops(body)
    assert not dropped, f"B-03: the client would drop {dropped}"


def test_b04_gcode_state_is_one_the_client_maps_and_an_idle_printer_reads_idle(probe):
    """B-04: `gcode_state` is one of the client's states (anything else reads `unknown`: no queue starts); an idle printer reads
    idle to the client (IDLE, or FINISH with `stg_cur` 255 after a print)."""
    state, stg = _state(probe), probe.get("stg_cur")
    probe.note("b04.state", {"gcode_state": state, "stg_cur": stg, "print_type": probe.get("print_type"),
                             "mc_print_stage": probe.get("mc_print_stage")})
    assert state in KNOWN_STATES or state in ACTIVE, f"B-04: gcode_state {state!r} is not a state the client or suite knows"
    if state in ACTIVE:
        pytest.skip(f"printer is busy ({state}); the idle half needs an idle printer")
    c = fed_client(probe)
    assert c.is_idle, f"B-04: the client reads gcode_state {state!r} / stg_cur {stg!r} as not idle (it is {c.state.state})"


def test_b05_the_ams_report_has_the_ids_and_colours_the_client_parses(probe):
    """B-05: `ams.ams[].id` and `tray[].id` are integers (global slot = unit*4 + tray, external spool 254), a loaded tray has
    `tray_type` and an 8-hex RGBA `tray_color`; the client parses one filament per loaded tray. Read from a fresh full report:
    an `ams` delta may carry only `tray_now`."""
    full = probe.pushall(timeout=20)
    assert full is not None, "B-05: no full report"
    body = full.body()
    ams, vt = body.get("ams") or {}, body.get("vt_tray")
    units = ams.get("ams") or []
    probe.note("b05.units", [{"id": u.get("id"), "trays": [{k: t.get(k) for k in ("id", "tray_type", "tray_color",
                                                                                     "tray_info_idx", "remain")}
                                                             for t in u.get("tray") or []]} for u in units])
    probe.note("b05.vt_tray", {k: (vt or {}).get(k) for k in ("id", "tray_type", "tray_color")} if vt else None)
    probe.note("b05.tray_now", ams.get("tray_now"))
    loaded = 0
    for u in units:
        assert str(u.get("id")).isdigit(), f"B-05: AMS unit id {u.get('id')!r} is not an integer"
        for t in u.get("tray") or []:
            assert str(t.get("id")).isdigit(), f"B-05: tray id {t.get('id')!r} in unit {u['id']} is not an integer"
            if (t.get("tray_type") or "").strip():
                loaded += 1
                color = str(t.get("tray_color") or "")
                assert len(color) == 8 and all(ch in "0123456789abcdefABCDEF" for ch in color), \
                    f"B-05: tray {u['id']}/{t['id']} colour {color!r} is not 8-hex RGBA"
    if vt and (vt.get("tray_type") or "").strip():
        loaded += 1
    probe.note("b05.loaded_trays", loaded)
    parsed = BambuMQTTClient._parse_ams(body)
    probe.note("b05.client_slots", [(f["slot"], f["type"], f["color"]) for f in parsed])
    assert len(parsed) == loaded, f"B-05: {loaded} loaded trays, the client parsed {len(parsed)}"
    assert all(f["slot"] == 254 or 0 <= f["slot"] < 4 * max(1, len(units)) for f in parsed)


def test_b06_the_client_fed_every_report_agrees_with_a_fresh_full_report(probe):
    """B-06: the printer sends a full report on pushall and only the changed keys afterwards (P1/A1 firmware; X1 sends full
    reports). The client keeps a reading until a report carries it again, so after the deltas it must agree with what a fresh
    full report says: state, temperatures, progress, fans, HMS, and the trays slot by slot. The client is fed only the reports
    from before that pushall, so a reading a delta wiped cannot be repaired by it."""
    if _state(probe) in ACTIVE:
        pytest.skip(f"printer is busy ({_state(probe)}): progress and fans move between the deltas and the full report")
    probe.observe(8)                                  # let some delta reports arrive after the fixture's pushall
    before = probe.mark()
    c = fed_client(probe)
    prints = [m for m in probe.reports() if m.section() == "print" and m.command == "push_status"]
    deltas = [m for m in prints if "gcode_state" not in m.body()]
    probe.note("b06.delta_reports", {"count": len(deltas), "full_report_keys": max((len(m.body()) for m in prints), default=0),
                                     "largest_delta_keys": max((len(m.body()) for m in deltas), default=0),
                                     "delta_keys": sorted({k for m in deltas for k in m.body()})})
    fresh = probe.pushall(timeout=20)
    assert fresh is not None, "B-06: no full report for the comparison"
    full = fresh.body()
    probe.note("b06.reports_during_compare", len(probe.reports(before)) - 1)
    assert c.state.state == full["gcode_state"] or (c.state.state == "unknown" and full["gcode_state"] not in KNOWN_STATES)
    temps = c.state.temperatures
    for key, field in (("nozzle", "nozzle_temper"), ("bed", "bed_temper")):         # these drift: allow what a second moves
        assert abs(temps.get(key, -999) - float(full[field])) < 3, f"B-06: client {key} {temps.get(key)} vs report {full[field]}"
    assert c.state.progress == float(full.get("mc_percent") or 0)
    assert c.state.fan_model == round(int(full.get("cooling_fan_speed") or 0) / 15 * 100)
    assert c.state.hms_errors == full.get("hms")
    held = sorted((f["slot"], f["type"], f["color"]) for f in c.state.ams_trays)
    reported = sorted((f["slot"], f["type"], f["color"]) for f in BambuMQTTClient._parse_ams(full))
    assert held == reported, f"B-06: the client holds trays {held}, the full report has {reported}"


def test_b07_every_report_is_a_single_section_json_object(probe):
    """B-07: everything on the report topic is a JSON object with one top-level section (`print`, `info`, `system`, ...); the
    client ignores anything but `print`. Notes each section's commands and the report cadence on an idle printer."""
    mark = probe.mark()
    probe.observe(10)
    reports = probe.reports()
    odd = [m.data for m in reports if not m.section()]
    probe.note("b07.sections", sorted({f"{m.section()}.{m.command}" for m in reports}))
    probe.note("b07.reports_in_10s", len(probe.reports(mark)))
    assert not odd, f"B-07: reports that are not a single-section object: {odd[:3]}"


def test_b08_get_version_answers_with_the_module_list(probe):
    """B-08: `info.get_version` → `info.module[]` with `name`/`sw_ver` (the firmware version decides whether third-party LAN
    control is locked down; recorded for that)."""
    reply = probe.request("info", "get_version", timeout=15)
    assert reply is not None, "B-08: no answer to get_version in 15 s"
    modules = reply.body().get("module")
    probe.note("b08.modules", [{k: m.get(k) for k in ("name", "sw_ver", "hw_ver", "project_name")} for m in modules or []])
    assert isinstance(modules, list) and modules, "B-08: no module list"
    assert all("name" in m and "sw_ver" in m for m in modules)


def test_b09_a_second_session_alongside(probe):
    """B-09: Themis shares the printer with Bambu Studio/Handy. Observation: is a second session accepted while the probe holds
    one, and does the first survive it? (The client's refusal warning blames a single-connection limit.)"""
    out = probe.try_connect(probe.username, probe.password, hold=3)
    probe.observe(1)
    first_alive = probe.connected
    probe.note("b09.second_session", {**out, "first_still_connected": first_alive, "drops": probe.disconnects[-3:]})
    if not first_alive:
        probe.reconnect()
    assert probe.pushall(timeout=20) is not None, "B-09: the first session no longer gets reports"


def test_b10_cloud_the_account_lists_the_printer_online(probe, bambu_contract_cfg):
    """B-10 (cloud): the account's bound devices (`iot-service/api/user/bind`) include this serial, online. Notes the record
    (access code redacted) — the cloud's view of the printer, next to the MQTT one."""
    cfg = bambu_contract_cfg
    if cfg["transport"] != "cloud":
        pytest.skip("cloud transport only")
    from protocol_verification.bambu_cloud import bound_devices, redact
    devices = bound_devices(cfg["region"], cfg["token"])
    probe.note("b10.devices", redact([{k: d.get(k) for k in ("dev_id", "name", "online", "print_status", "dev_model_name",
                                                             "dev_product_name", "nozzle_diameter", "dev_access_code")}
                                      for d in devices]))
    mine = [d for d in devices if d.get("dev_id") == cfg["serial"]]
    assert mine, f"B-10: serial {cfg['serial']} is not bound to this account ({[d.get('dev_id') for d in devices]})"
    assert mine[0].get("online") is True, "B-10: the cloud says the printer is offline"


# -------------------------------------------------------------------------------------------------------------------- write

def test_b20_the_chamber_light_follows_the_clients_ledctrl(probe, require_write):
    """B-20: the client's `system.ledctrl` (`chamber_light`, then `chamber_light2` for printers with two) switches the light and
    `lights_report` follows. Restored to how it was."""
    def light() -> str | None:
        return next((e.get("mode") for e in probe.get("lights_report") or [] if e.get("node") == "chamber_light"), None)

    before = light()
    probe.note("b20.lights_before", probe.get("lights_report"))
    if before is None:
        pytest.skip("no chamber_light in lights_report")
    target = before != "on"
    try:
        mark = _send(probe, client_payloads(lambda c: c.set_chamber_light(target), probe.serial))
        probe.note("b20.echo", _echo(probe, mark, "ledctrl"))
        want = "on" if target else "off"
        ok = probe.wait_report(lambda p: any(e.get("node") == "chamber_light" and e.get("mode") == want
                                             for e in p.get("lights_report") or []), timeout=10)
        assert ok, f"B-20: lights_report never showed chamber_light {want} ({probe.get('lights_report')})"
    finally:
        _send(probe, client_payloads(lambda c: c.set_chamber_light(before == "on"), probe.serial))
        probe.wait_report(lambda p: any(e.get("node") == "chamber_light" and e.get("mode") == before
                                        for e in p.get("lights_report") or []), timeout=10)


def test_b21_pause_resume_stop_on_an_idle_printer_change_nothing(probe, require_write):
    """B-21: the client's pause/resume/stop on an idle printer leave it idle and the link up. Notes the printer's answers
    (`result`/`reason`), which the client does not read yet."""
    _idle(probe)
    echoes = {}
    for name, action in (("pause", lambda c: c.pause_print()), ("resume", lambda c: c.resume_print()),
                         ("stop", lambda c: c.stop_print())):
        mark = _send(probe, client_payloads(action, probe.serial))
        echoes[name] = _echo(probe, mark, name)
    probe.note("b21.echoes", echoes)
    probe.observe(2)
    assert _state(probe) not in ACTIVE, f"B-21: an idle printer went {_state(probe)}"
    _alive(probe, "B-21")


def test_b22_a_noop_gcode_line_is_accepted(probe, require_write):
    """B-22: the client's `print.gcode_line` (M400: wait for moves, a no-op when idle) is accepted and the link stays up. Notes the
    echo."""
    _idle(probe)
    mark = _send(probe, client_payloads(lambda c: c.send_gcode("M400"), probe.serial))
    probe.note("b22.echo", _echo(probe, mark, "gcode_line"))
    _alive(probe, "B-22")


def test_b23_an_unknown_command_does_not_drop_the_link(probe, require_write):
    """B-23: an unknown `print` command is ignored (or refused) without dropping the link."""
    mark = probe.mark()
    probe.publish({"print": {"command": "themis_contract_no_such_command", "sequence_id": probe.sequence_id()}})
    probe.note("b23.echo", _echo(probe, mark, "themis_contract_no_such_command"))
    _alive(probe, "B-23")


# ------------------------------------------------------------------------------------------------------------------- motion

def test_b30_a_bed_setpoint_by_gcode_line_shows_in_the_report(probe, require_motion):
    """B-30: `send_gcode("M140 S40")` sets the bed target (`bed_target_temper` follows); `M140 S0` puts it back. Skipped unless
    the bed target starts at 0."""
    _idle(probe)
    if float(probe.get("bed_target_temper") or 0) != 0:
        pytest.skip(f"bed target is {probe.get('bed_target_temper')}, not 0")
    restored = False
    try:
        _send(probe, client_payloads(lambda c: c.send_gcode("M140 S40"), probe.serial))
        assert probe.wait_report(lambda p: float(p.get("bed_target_temper") or 0) == 40, timeout=20), \
            f"B-30: bed_target_temper stayed {probe.get('bed_target_temper')}"
    finally:
        _send(probe, client_payloads(lambda c: c.send_gcode("M140 S0"), probe.serial))
        restored = probe.wait_report(lambda p: float(p.get("bed_target_temper") or 0) == 0, timeout=20)
        probe.note("b30.restored", restored)
    assert restored, "B-30: the bed target did not go back to 0 — set it to 0 on the printer"


def test_b31_the_part_fan_reports_in_gears_of_fifteen(probe, require_motion):
    """B-31: `cooling_fan_speed` is a 0–15 gear (the client scales by /15). `M106 P1 S255` → 15, `M106 P1 S0` → 0."""
    _idle(probe)
    restored = False
    try:
        _send(probe, client_payloads(lambda c: c.send_gcode("M106 P1 S255"), probe.serial))
        assert probe.wait_report(lambda p: int(p.get("cooling_fan_speed") or 0) > 0, timeout=20), "B-31: the fan never reported on"
        probe.observe(2)
        probe.note("b31.full_speed_value", probe.get("cooling_fan_speed"))
        assert int(probe.get("cooling_fan_speed")) == 15, f"B-31: full speed reads {probe.get('cooling_fan_speed')}, not gear 15"
    finally:
        _send(probe, client_payloads(lambda c: c.send_gcode("M106 P1 S0"), probe.serial))
        restored = probe.wait_report(lambda p: int(p.get("cooling_fan_speed") or 0) == 0, timeout=20)
        probe.note("b31.restored", restored)
    assert restored, "B-31: the fan stayed on — turn it off on the printer"


# -------------------------------------------------------------------------------------------------------------------- print

def _print_file(probe: BambuProbe, files_client, seconds: int, tag: str) -> tuple[str, bool]:
    """(the name to start, whether the suite uploaded it). LAN uploads a dwell archive; otherwise the configured print file."""
    configured = os.environ.get("THEMIS_VERIFY_BAMBU_PRINT_FILE")
    if configured:
        if os.environ.get("THEMIS_VERIFY_ALLOW_MOTION") != "1":
            pytest.skip("THEMIS_VERIFY_BAMBU_PRINT_FILE is a real print (it heats and moves): needs THEMIS_VERIFY_ALLOW_MOTION=1 too")
        return configured, False
    if files_client is None:
        pytest.skip("the cloud has no file transfer: set THEMIS_VERIFY_BAMBU_PRINT_FILE to a file already on the printer "
                    "(that is a REAL print)")
    name = _name(tag)
    assert files_client.upload_file(dwell_3mf(seconds), name), f"FTPS upload of {name} failed"
    return name, True


def _start(probe: BambuProbe, name: str) -> int:
    """Publish the client's own start payload for `name`. Bed levelling, flow calibration, timelapse and AMS are off (per-printer
    settings); the client always asks for vibration calibration, which moves the axes, so without the motion tier the suite
    turns it off and notes that it did."""
    payloads = client_payloads(lambda c: c.start_print(name, StartPrintOptions(plate_id=1)), probe.serial,
                               bed_leveling=False, flow_cali=False, timelapse=False, use_ams=False)
    if os.environ.get("THEMIS_VERIFY_ALLOW_MOTION") != "1":
        payloads[0]["print"]["vibration_cali"] = False
    probe.note(f"start.{name}", payloads[0])
    return _send(probe, payloads)


def _cleanup(probe: BambuProbe, files_client, name: str, uploaded: bool) -> None:
    """Stop a print the check left running (a failure, a timeout, Ctrl-C), then delete the file the suite uploaded."""
    if _state(probe) in ACTIVE:
        _send(probe, client_payloads(lambda c: c.stop_print(), probe.serial))
        probe.note(f"cleanup.{name}.stopped", probe.wait_report(lambda p: p.get("gcode_state") not in ACTIVE, timeout=90))
    if uploaded and files_client is not None:
        probe.note(f"cleanup.{name}.deleted", files_client.delete_file(name))


def _states_since(probe: BambuProbe, mark: int) -> list[str]:
    out: list[str] = []
    for m in probe.reports(mark):
        s = m.body().get("gcode_state") if m.section() == "print" else None
        if s and (not out or out[-1] != s):
            out.append(str(s))
    return out


def _wait_active(probe: BambuProbe, mark: int, what: str) -> None:
    if not probe.wait_report(lambda p: p.get("gcode_state") in ACTIVE, timeout=90):
        probe.note(f"{what}.refused", {"print_error": probe.get("print_error"), "hms": probe.get("hms"),
                                       "states": _states_since(probe, mark)})
        pytest.fail(f"{what}: the print never started (gcode_state {_state(probe)!r}, print_error {probe.get('print_error')!r})")


def test_b40_a_print_started_with_the_clients_payload_runs_to_completion(probe, files_client, require_write, require_print):
    """B-40: the client's `project_file` start (`url: ftp://<name>`, plate 1) is accepted and runs; the job is never idle mid-print;
    the client reads it as printing; it ends FINISH. Notes `subtask_name` against the file name (the delete guard compares stems)
    and whether the cloud accepts an `ftp://` start at all."""
    _idle(probe)
    name, uploaded = _print_file(probe, files_client, 20, "b40")
    try:
        mark = _start(probe, name)
        _wait_active(probe, mark, "B-40")
        probe.wait_report(lambda p: p.get("gcode_state") == "RUNNING" or p.get("gcode_state") in TERMINAL, timeout=120)
        probe.note("b40.while_printing", {k: probe.get(k) for k in ("gcode_state", "subtask_name", "gcode_file", "mc_percent",
                                                                    "mc_remaining_time", "stg_cur", "print_type")})
        assert fed_client(probe).is_printing or _state(probe) in TERMINAL, "B-40: the client did not read the running job as printing"
        timeout = int(os.environ.get("THEMIS_VERIFY_BAMBU_PRINT_TIMEOUT") or 900)
        ended = probe.wait_report(lambda p: p.get("gcode_state") in ("FINISH", "FAILED"), timeout=timeout)
        states = _states_since(probe, mark)
        probe.note("b40.states", states)
        probe.note("b40.end", {k: probe.get(k) for k in ("gcode_state", "stg_cur", "mc_percent", "print_error")})
        assert ended, f"B-40: the print did not end within {timeout} s (states {states})"
        assert "IDLE" not in states, f"B-40: the job went IDLE mid-print ({states})"
        assert _state(probe) == "FINISH", f"B-40: ended {_state(probe)} (print_error {probe.get('print_error')!r})"
    finally:
        _cleanup(probe, files_client, name, uploaded)


def test_b41_pause_resume_and_stop_a_running_print(probe, files_client, require_write, require_print, require_motion):
    """B-41: on a running print the client's pause → PAUSE, resume → RUNNING, stop → FAILED (or straight to IDLE), never FINISH.
    Needs the motion tier (pause and stop park the head). Notes the answer to a second start while printing. Only on the
    suite's own dwell archive: a real print file would start onto the part B-40 just printed."""
    if os.environ.get("THEMIS_VERIFY_BAMBU_PRINT_FILE"):
        pytest.skip("a real print file prints only once per run (B-40): the plate now holds that part")
    _idle(probe)
    name, uploaded = _print_file(probe, files_client, 300, "b41")
    try:
        mark = _start(probe, name)
        _wait_active(probe, mark, "B-41")
        assert probe.wait_report(lambda p: p.get("gcode_state") == "RUNNING", timeout=180), \
            f"B-41: never RUNNING ({_states_since(probe, mark)})"
        m2 = _start(probe, name)
        probe.note("b41.second_start", {"echo": _echo(probe, m2, "project_file"), "state": _state(probe)})
        _send(probe, client_payloads(lambda c: c.pause_print(), probe.serial))
        assert probe.wait_report(lambda p: p.get("gcode_state") == "PAUSE", timeout=60), f"B-41: pause → {_state(probe)}"
        assert fed_client(probe).is_printing, "B-41: the client does not count PAUSE as printing"
        _send(probe, client_payloads(lambda c: c.resume_print(), probe.serial))
        assert probe.wait_report(lambda p: p.get("gcode_state") == "RUNNING", timeout=60), f"B-41: resume → {_state(probe)}"
        _send(probe, client_payloads(lambda c: c.stop_print(), probe.serial))
        assert probe.wait_report(lambda p: p.get("gcode_state") in ("FAILED", "IDLE"), timeout=90), f"B-41: stop → {_state(probe)}"
        states = _states_since(probe, mark)
        probe.note("b41.states", states)
        assert "FINISH" not in states, f"B-41: a stopped print reported FINISH ({states})"
    finally:
        _cleanup(probe, files_client, name, uploaded)


# --------------------------------------------------------------------------------------------------------------------- slow

def test_b50_an_idle_link_stays_open(probe, require_slow):
    """B-50: with MQTT keepalive (60 s) an idle link stays open well past two keepalive periods; notes the longest silence."""
    mark = probe.mark()
    drops = len(probe.disconnects)
    probe.observe(130)
    incoming = [m.t for m in probe.reports(mark)]
    gaps = [b - a for a, b in zip(incoming, incoming[1:], strict=False)]
    probe.note("b50.longest_silence_s", round(max(gaps), 1) if gaps else None)
    assert probe.connected and len(probe.disconnects) == drops, f"B-50: the link dropped ({probe.disconnects[drops:]})"



