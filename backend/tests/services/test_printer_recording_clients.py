"""Recordings against virtual printers: the real Moonraker (Snapmaker / generic Klipper) and Elegoo SDCP client code over
in-memory stand-ins for the documented protocols, plus the shared HTTP media helper and the mock plugin's demo clips.
Whether real firmware agrees is `backend/protocol_verification/test_*_recordings.py`."""
import httpx
import pytest

from app.plugins._protocols.http_media import open_http_media, pin_to_host, stream_bytes
from app.services.abstract_printer_client import (
    AbstractPrinterClient, RangeNotSatisfiable, RecordingUnavailable,
)
from tests.virtual_printers import fake_moonraker as moon_fake
from tests.virtual_printers import fake_sdcp

VIDEO = bytes(range(256)) * 40          # 10 240 bytes, every offset distinguishable


def _read(stream) -> bytes:
    try:
        return b"".join(stream.chunks)
    finally:
        stream.close()


# ── shared helpers ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("ref,expected", [
    ("http://10.9.9.9:3030/local/aic_tlp/a b.mp4", "http://192.0.2.40:3030/local/aic_tlp/a b.mp4"),   # host replaced, port kept
    ("http://evil.example/x.mp4?q=1#frag", "http://192.0.2.40/x.mp4?q=1"),
    ("https://user:pw@evil.example:8443/x", "https://192.0.2.40:8443/x"),                             # credentials dropped
    ("/local/aic_tlp/t.mp4", "http://192.0.2.40:3030/local/aic_tlp/t.mp4"),
    ("local/aic_tlp/t.mp4", "http://192.0.2.40:3030/local/aic_tlp/t.mp4"),
])
def test_pin_to_host_never_leaves_the_printer(ref, expected):
    assert pin_to_host(ref, "192.0.2.40", 3030) == expected


def test_pin_to_host_brackets_an_ipv6_printer():
    assert pin_to_host("/t.mp4", "fd00::7", 3030) == "http://[fd00::7]:3030/t.mp4"
    assert pin_to_host("http://evil.example:8080/t.mp4", "fd00::7", 3030) == "http://[fd00::7]:8080/t.mp4"


@pytest.mark.parametrize("ref", ["", "   ", "file:///etc/passwd", "ftp://192.0.2.40/x", "/x\r\nHost: evil", "http://h:notaport/x"])
def test_pin_to_host_refuses_what_is_not_an_http_reference(ref):
    assert pin_to_host(ref, "192.0.2.40", 3030) is None


@pytest.mark.parametrize("spec,status,body,content_range", [
    (None, 200, VIDEO, None),
    ("bytes=0-99", 206, VIDEO[:100], "bytes 0-99/10240"),
    ("bytes=10000-", 206, VIDEO[10000:], "bytes 10000-10239/10240"),
    ("bytes=-40", 206, VIDEO[-40:], "bytes 10200-10239/10240"),
    ("bytes=10200-99999", 206, VIDEO[10200:], "bytes 10200-10239/10240"),
])
def test_stream_bytes_answers_ranges_like_a_static_server(spec, status, body, content_range):
    s = stream_bytes(VIDEO, spec, content_type="video/mp4")
    assert (s.status_code, s.content_range, s.content_length) == (status, content_range, len(body))
    assert _read(s) == body


def test_stream_bytes_out_of_range_is_416_with_the_size():
    with pytest.raises(RangeNotSatisfiable) as exc:
        stream_bytes(VIDEO, "bytes=10240-")
    assert exc.value.size == 10240


def test_open_http_media_passes_the_range_through_and_reports_the_answer(monkeypatch):
    printer = fake_sdcp.VirtualSdcp()
    printer.http_files["/v.mp4"] = VIDEO
    monkeypatch.setattr(httpx, "stream", printer.http_stream)

    s = open_http_media("http://192.0.2.40:3030/v.mp4", byte_range="bytes=256-511", filename="v.mp4")
    assert (s.status_code, s.content_range, s.content_type, s.accept_ranges) == (206, "bytes 256-511/10240", "video/mp4", True)
    assert _read(s) == VIDEO[256:512]

    printer.honour_ranges = False            # a server that ignores Range: the whole file, as a plain 200 — still correct HTTP
    s = open_http_media("http://192.0.2.40:3030/v.mp4", byte_range="bytes=256-511")
    assert (s.status_code, s.content_range, s.content_length) == (200, None, len(VIDEO))
    assert _read(s) == VIDEO

    assert open_http_media("http://192.0.2.40:3030/missing.mp4") is None
    printer.honour_ranges = True
    with pytest.raises(RangeNotSatisfiable):
        open_http_media("http://192.0.2.40:3030/v.mp4", byte_range="bytes=99999-")
    assert printer.open_streams == 0                                   # every answer released, the 404 and 416 included
    assert all(h.get("Accept-Encoding") == "identity" for h in printer.sent_headers)   # Content-Length stays true


# ── Moonraker (Snapmaker U1 + generic Klipper share the base) ────────────────

@pytest.fixture
def moon(monkeypatch):
    server = moon_fake.VirtualMoonraker()
    server.timelapse = {
        "timelapse_benchy_20261201_0930.mp4": {"data": VIDEO, "modified": 1_764_581_400.0},
        "timelapse_benchy_20261201_0930.jpg": {"data": b"\xff\xd8JPEG", "modified": 1_764_581_400.0},
        "timelapse_cube_20261205_1200.mp4": {"data": b"newer", "modified": 1_764_936_000.0},
        "old/clip.mkv": {"data": b"mkv", "modified": 1_700_000_000.0},
        "notes.txt": {"data": b"x", "modified": 1_764_936_000.0},
    }
    moon_fake.install(monkeypatch, server)
    return moon_fake.make_client(), server


def test_moonraker_lists_timelapse_videos_newest_first_with_previews_and_print_names(moon):
    client, _ = moon
    recs = client.list_recordings()
    assert [r.id for r in recs] == ["timelapse_cube_20261205_1200.mp4", "timelapse_benchy_20261201_0930.mp4", "old/clip.mkv"]
    benchy = recs[1]
    assert (benchy.name, benchy.size, benchy.has_thumbnail, benchy.print_name, benchy.status) == \
        ("timelapse_benchy_20261201_0930.mp4", len(VIDEO), True, "benchy", "ready")
    assert benchy.created_at == "2025-12-01T09:30:00+00:00"
    assert (recs[0].has_thumbnail, recs[2].print_name, recs[2].name) == (False, None, "clip.mkv")


def test_moonraker_streams_a_recording_with_ranges_and_its_preview(moon):
    client, _ = moon
    s = client.open_recording("timelapse_benchy_20261201_0930.mp4", "bytes=1000-1999")
    assert (s.status_code, s.content_range, s.content_type, s.filename) == \
        (206, "bytes 1000-1999/10240", "video/mp4", "timelapse_benchy_20261201_0930.mp4")
    assert _read(s) == VIDEO[1000:2000]
    assert _read(client.open_recording("timelapse_benchy_20261201_0930.mp4")) == VIDEO

    thumb = client.open_recording_thumbnail("timelapse_benchy_20261201_0930.mp4")
    assert thumb.content_type == "image/jpeg" and _read(thumb) == b"\xff\xd8JPEG"
    assert client.open_recording_thumbnail("timelapse_cube_20261205_1200.mp4") is None
    assert client.open_recording("gone.mp4") is None
    assert client.open_recording("notes.txt") is None                 # only videos open as recordings


@pytest.mark.parametrize("bad", ["../moonraker.conf", "/etc/passwd", "a/../../b.mp4", "a//b.mp4", "x\r\n.mp4", "a\\..\\b.mp4"])
def test_moonraker_refuses_ids_that_escape_the_root(moon, bad):
    client, server = moon
    before = len(server.requests)
    with pytest.raises(ValueError):
        client.open_recording(bad + ("" if bad.endswith(".mp4") else ".mp4"))
    with pytest.raises(ValueError):
        client.open_recording_thumbnail(bad)
    assert len(server.requests) == before                              # refused before anything went to the printer


def test_moonraker_delete_removes_the_video_and_its_preview(moon):
    client, server = moon
    assert client.delete_recording("timelapse_benchy_20261201_0930.mp4") is True
    assert "timelapse_benchy_20261201_0930.mp4" not in server.timelapse
    assert "timelapse_benchy_20261201_0930.jpg" not in server.timelapse
    assert [r.id for r in client.list_recordings()] == ["timelapse_cube_20261205_1200.mp4", "old/clip.mkv"]
    assert client.delete_recording("notes.txt") is False and "notes.txt" in server.timelapse


def test_moonraker_delete_keeps_a_preview_another_video_still_uses(moon):
    client, server = moon
    server.timelapse["timelapse_benchy_20261201_0930.mkv"] = {"data": b"mkv", "modified": 1_764_581_400.0}
    assert client.delete_recording("timelapse_benchy_20261201_0930.mp4") is True
    assert "timelapse_benchy_20261201_0930.jpg" in server.timelapse


def test_moonraker_delete_of_a_bad_id_is_the_callers_error(moon):
    client, server = moon
    before = len(server.requests)
    with pytest.raises(ValueError):
        client.delete_recording("../escape.mp4")
    assert len(server.requests) == before


def test_moonraker_without_a_timelapse_root_is_unavailable_not_empty(moon):
    client, server = moon
    server.timelapse = None
    with pytest.raises(RecordingUnavailable, match="moonraker-timelapse"):
        client.list_recordings()
    server.timelapse = {}
    assert client.list_recordings() == []


def test_moonraker_listing_failure_raises_rather_than_reporting_nothing(moon):
    client, server = moon
    server.fail_paths["/server/files/list"] = 500
    with pytest.raises(httpx.HTTPStatusError):
        client.list_recordings()


def test_every_moonraker_plugin_advertises_recordings():
    from app.plugins.moonraker.client import MoonrakerClient
    from app.plugins.snapmaker.client import SnapmakerExtendedClient
    for cls in (SnapmakerExtendedClient, MoonrakerClient):
        caps = cls(ip_address="192.0.2.1").get_capabilities()
        assert caps.recordings and caps.recording_delete, cls.__name__


# ── Elegoo Centauri over virtual SDCP ────────────────────────────────────────

@pytest.fixture
def elegoo(monkeypatch):
    printer = fake_sdcp.VirtualSdcp()
    printer.history = [
        fake_sdcp.task("t-old", "Cube.gcode", video="http://192.0.2.40:3030/local/aic_tlp/Cube.mp4",
                       thumb="/local/aic_tlp/Cube.png", begin=1_765_000_000, end=1_765_003_600),
        fake_sdcp.task("t-none", "NoCamera.gcode", status=0),
        fake_sdcp.task("t-deleted", "Gone.gcode", status=2, video="/local/aic_tlp/Gone.mp4"),
        fake_sdcp.task("t-gen", "Busy.gcode", status=3, begin=1_765_100_000, end=1_765_100_600),
        fake_sdcp.task("t-fail", "Broken.gcode", status=4, begin=1_765_050_000, end=1_765_050_100),
        # the printer reports an address on another host: Themis must still only talk to the printer itself
        fake_sdcp.task("t-new", "Benchy.gcode", video="http://10.66.66.66:3030/local/aic_tlp/Benchy.mp4",
                       begin=1_765_200_000, end=1_765_205_400),
    ]
    printer.http_files = {"/local/aic_tlp/Cube.mp4": VIDEO, "/local/aic_tlp/Cube.png": b"\x89PNG",
                          "/local/aic_tlp/Benchy.mp4": b"benchy-bytes"}
    return fake_sdcp.install(monkeypatch, printer), printer


def test_elegoo_lists_timelapses_from_print_history(elegoo):
    client, printer = elegoo
    recs = {r.id: r for r in client.list_recordings()}

    assert list(recs) == ["t-new", "t-gen", "t-fail", "t-old"]            # newest first; not-shot and deleted skipped
    assert [(c, d) for c, d in printer.requests] == [(320, {}), (321, {"Id": [t["TaskId"] for t in printer.history]})]
    old = recs["t-old"]
    assert (old.name, old.status, old.has_thumbnail, old.print_name, old.print_seconds, old.size) == \
        ("Cube.mp4", "ready", True, "Cube.gcode", 3600, None)
    assert old.created_at == "2025-12-06T06:46:40+00:00"
    assert (recs["t-gen"].status, recs["t-fail"].status, recs["t-gen"].name) == ("processing", "failed", "Busy.mp4")


def test_elegoo_asks_for_details_in_batches(elegoo):
    client, printer = elegoo
    printer.history = [fake_sdcp.task(f"t{i}", f"P{i}.gcode", video=f"/v{i}.mp4", begin=1_765_000_000 + i,
                                      end=1_765_000_100 + i) for i in range(45)]
    assert len(client.list_recordings()) == 45
    assert [len(d["Id"]) for c, d in printer.requests if c == 321] == [20, 20, 5]


def test_elegoo_streams_the_video_from_the_printer_itself(elegoo):
    client, printer = elegoo
    s = client.open_recording("t-old", "bytes=0-9")
    assert (s.status_code, s.content_range, s.filename) == (206, "bytes 0-9/10240", "Cube.mp4")
    assert _read(s) == VIDEO[:10]

    assert _read(client.open_recording("t-new")) == b"benchy-bytes"
    assert printer.fetched[-1] == "http://192.0.2.40:3030/local/aic_tlp/Benchy.mp4"     # not 10.66.66.66
    assert all(u.startswith("http://192.0.2.40:") for u in printer.fetched)
    assert printer.requests[-1] == (321, {"Id": ["t-new"]})           # the address is re-read from the printer, never cached

    thumb = client.open_recording_thumbnail("t-old")
    assert thumb.content_type == "image/png" and _read(thumb) == b"\x89PNG"
    assert client.open_recording_thumbnail("t-new") is None           # no Thumbnail reported
    assert printer.open_streams == 0                                   # read to the end = released


def test_elegoo_unready_recordings_say_why(elegoo):
    client, _ = elegoo
    with pytest.raises(RecordingUnavailable, match="still being generated"):
        client.open_recording("t-gen")
    with pytest.raises(RecordingUnavailable, match="failed"):
        client.open_recording("t-fail")
    with pytest.raises(RecordingUnavailable, match="deleted"):
        client.open_recording("t-deleted")
    assert client.open_recording("no-such-task") is None


@pytest.mark.parametrize("bad", ["../x", "a/b", "x\r\n", "a?b", "x" * 129, ""])
def test_elegoo_refuses_ids_that_are_not_task_ids(elegoo, bad):
    client, printer = elegoo
    with pytest.raises(ValueError):
        client.open_recording(bad)
    assert printer.requests == []


def test_elegoo_history_request_that_is_not_answered_is_an_error(elegoo, monkeypatch):
    client, printer = elegoo
    printer.send = lambda text: None                                   # the printer never answers
    import app.plugins.elegoo_centauri.client as mod
    monkeypatch.setattr(mod, "_ACK_TIMEOUT", 0.05)
    with pytest.raises(RuntimeError):
        client.list_recordings()


def test_elegoo_advertises_recordings_without_delete():
    from app.plugins.elegoo_centauri.client import ElegooCentauriClient
    caps = ElegooCentauriClient(ip_address="192.0.2.1").get_capabilities()
    assert caps.recordings and not caps.recording_delete
    assert ElegooCentauriClient.delete_recording is AbstractPrinterClient.delete_recording


def test_bambu_recordings_are_off_until_verified_on_hardware():
    from app.plugins.bambu.client import BambuMQTTClient
    assert not BambuMQTTClient.get_capabilities(object.__new__(BambuMQTTClient)).recordings
    assert BambuMQTTClient.list_recordings is AbstractPrinterClient.list_recordings


# ── mock plugin ──────────────────────────────────────────────────────────────

def test_mock_plugin_serves_its_demo_timelapses():
    from app.plugins.mock.client import MockPrinterClient
    client = MockPrinterClient()
    recs = client.list_recordings()
    assert [r.status for r in recs].count("processing") == 1 and all(r.created_at for r in recs)
    ready = next(r for r in recs if r.status == "ready")
    whole = _read(client.open_recording(ready.id))
    assert whole[4:8] == b"ftyp" and len(whole) == ready.size                 # a real MP4
    part = client.open_recording(ready.id, "bytes=0-7")
    assert part.status_code == 206 and _read(part) == whole[:8]
    assert _read(client.open_recording_thumbnail(ready.id))[:2] == b"\xff\xd8"  # a JPEG
    with pytest.raises(RecordingUnavailable):
        client.open_recording(next(r.id for r in recs if r.status == "processing"))
    assert client.delete_recording(ready.id) and ready.id not in [r.id for r in client.list_recordings()]
    assert ready.id in [r.id for r in MockPrinterClient().list_recordings()]  # per printer
