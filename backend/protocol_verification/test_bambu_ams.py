"""Bambu AMS RFID assumptions behind `app/plugins/bambu/rfid.py`: which tray fields carry the tag and the maker's material code.
And those behind `app/plugins/bambu/slot_filament.py` (writes one slot, then puts it back; opt-in)."""
import time

import pytest

from app.plugins.bambu import rfid
from app.plugins.bambu.client import BambuMQTTClient
from app.services.abstract_printer_client import SlotFilament


@pytest.fixture
def live_trays(bambu_cfg):
    """Raw AMS trays from a real printer's `pushall` report (read-only)."""
    import json
    import ssl
    import threading
    import paho.mqtt.client as mqtt
    serial = pytest.importorskip("os").environ.get("THEMIS_VERIFY_BAMBU_SERIAL")
    if not serial:
        pytest.skip("set THEMIS_VERIFY_BAMBU_SERIAL (the printer's serial number)")
    got, done = {}, threading.Event()
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1) if hasattr(mqtt, "CallbackAPIVersion") else mqtt.Client()
    c.username_pw_set("bblp", bambu_cfg["access_code"])
    c.tls_set(cert_reqs=ssl.CERT_NONE)
    c.tls_insecure_set(True)

    def on_connect(cl, *_):
        cl.subscribe(f"device/{serial}/report")
        cl.publish(f"device/{serial}/request", json.dumps({"pushing": {"command": "pushall", "version": 1, "push_target": 1}}))

    def on_message(cl, _u, msg):
        p = json.loads(msg.payload).get("print") or {}
        if "ams" in p:
            got["print"] = p
            done.set()

    c.on_connect, c.on_message = on_connect, on_message
    c.connect(bambu_cfg["host"], 8883, 30)
    c.loop_start()
    try:
        assert done.wait(30), "no AMS report within 30 s"
    finally:
        c.loop_stop()
        c.disconnect()
    return got["print"]


def test_tagged_spools_report_a_tag_id_and_a_material_code(live_trays):
    trays = [t for u in (live_trays.get("ams") or {}).get("ams", []) for t in u.get("tray", []) if t.get("tray_type")]
    print("AMS trays:", *[{k: t.get(k) for k in ("id", "tray_type", "tray_sub_brands", "tray_uuid", "tag_uid", "tray_info_idx")}
                         for t in trays], sep="\n  ")
    tagged = [t for t in trays if rfid.has_tag(t)]
    if not tagged:
        pytest.skip("no RFID-tagged spool loaded")
    assert all(t.get("tray_info_idx") for t in tagged), "a tagged spool should carry its material code (tray_info_idx)"


def test_decoded_manufacturers_for_the_loaded_spools(live_trays):
    for slot in BambuMQTTClient._parse_ams(live_trays):
        print(slot["ams_tray_id"], slot["filament_id"], "->", slot["manufacturer"])


def test_tray_ids_are_unit_times_four_plus_tray_and_empty_trays_are_left_out(live_trays):
    """PR #173 (BIZ-235): `ams_mapping` sends these global tray ids (unit*4 + tray, external spool 254), indexed by model filament.
    Empty trays are left out of the loaded list, so list positions shift when a tray empties: the claim plan records each slot's
    tray id and dispatch re-checks it (filament_matching.still_loaded). Read-only."""
    raw = [(int(u.get("id", 0)), int(t.get("id", 0)), bool((t.get("tray_type") or "").strip()))
           for u in (live_trays.get("ams") or {}).get("ams", []) for t in u.get("tray", [])]
    parsed = [s for s in BambuMQTTClient._parse_ams(live_trays) if s.get("ams_unit") is not None]
    print("raw trays (unit, tray, loaded):", raw)
    print("parsed:", [(s["ams_unit"], s["ams_tray_id"], s["type"]) for s in parsed])
    if not raw:
        pytest.skip("no AMS unit reported")
    assert [s["ams_tray_id"] for s in parsed] == [u * 4 + t for u, t, loaded in raw if loaded]
    vt = live_trays.get("vt_tray")
    if isinstance(vt, dict) and (vt.get("tray_type") or "").strip():
        assert any(s["ams_tray_id"] == 254 for s in BambuMQTTClient._parse_ams(live_trays))


@pytest.fixture
def slot_printer(bambu_cfg, require_write):
    """A connected client for the printer whose AMS slot may be changed."""
    serial = pytest.importorskip("os").environ.get("THEMIS_VERIFY_BAMBU_SERIAL")
    if not serial:
        pytest.skip("set THEMIS_VERIFY_BAMBU_SERIAL (the printer's serial number)")
    client = BambuMQTTClient(bambu_cfg["host"], serial, bambu_cfg["access_code"])
    client.connect()
    try:
        _until(lambda: client.connected and client._topology_report.get("ams"), "no AMS report")
        yield client
    finally:
        client.disconnect()


def _until(ready, what, timeout=30.0):
    deadline = time.monotonic() + timeout
    while not ready():
        assert time.monotonic() < deadline, what
        time.sleep(0.05)


WRITTEN = ("tray_info_idx", "tray_type", "tray_color", "nozzle_temp_min", "nozzle_temp_max")


def _trays(client):
    client.refresh_topology({"nozzle_sizes_mm": [0.4]})
    return {int(u["id"]) * 4 + int(t["id"]): {k: str(t.get(k)) for k in (*WRITTEN, "tag_uid", "cali_idx")}
            for u in client._topology_report["ams"]["ams"] for t in u["tray"]}


def test_a_slot_takes_a_new_filament_answers_for_it_and_can_be_put_back(slot_printer):
    """Writes the first loaded, untagged slot: PETG in an odd colour, then exactly what it held before."""
    client = slot_printer
    before = _trays(client)
    raw = {int(u["id"]) * 4 + int(t["id"]): t for u in client._topology_report["ams"]["ams"] for t in u["tray"]}
    slot = next((i for i, t in raw.items() if t.get("tray_type") and not rfid.has_tag(t)), None)
    if slot is None:
        pytest.skip("no loaded spool without a tag")
    print(f"slot {slot} before:", before[slot])
    try:
        client.set_slot_filament(str(slot), SlotFilament("PETG", "standard", "#12AB34", 235))       # raises unless the printer confirms it
        _until(lambda: _trays(client)[slot]["tray_color"] == "12AB34FF", "the printer confirmed the change but never reported it")
        changed = _trays(client)
        print(f"slot {slot} changed:", changed[slot])
        assert {k: changed[slot][k] for k in WRITTEN} == {
            "tray_info_idx": "GFG99", "tray_type": "PETG", "tray_color": "12AB34FF", "nozzle_temp_min": "220", "nozzle_temp_max": "270"}
        assert {i: t for i, t in changed.items() if i != slot} == {i: t for i, t in before.items() if i != slot}
    finally:
        was = before[slot]
        client._publish({"print": {
            "sequence_id": "restore", "command": "ams_filament_setting", "ams_id": slot // 4, "slot_id": slot % 4, "tray_id": slot % 4,
            **{k: was[k] for k in WRITTEN[:3]}, "nozzle_temp_min": int(was["nozzle_temp_min"]), "nozzle_temp_max": int(was["nozzle_temp_max"])}})
        _until(lambda: _trays(client)[slot] == was, f"PUT SLOT {slot} BACK BY HAND: {was}")
    print(f"slot {slot} after:", _trays(client)[slot])
    assert _trays(client) == before
