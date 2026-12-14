"""Printer recordings API: capability gating, the merged view, and the streaming proxy (ranges, download vs inline, errors).
The clients are stand-ins that implement the contract; the real plugin code runs against virtual printers in
tests/services/test_printer_recording_clients.py."""
import time

import pytest
import pytest_asyncio

from app.plugins._protocols.http_media import stream_bytes
from app.services.abstract_printer_client import (
    PrinterCapabilities, PrinterRecording, RangeNotSatisfiable, RecordingStream, RecordingUnavailable,
)
from app.services.printer_manager import printer_manager
from tests.waiting import wait_until

VIDEO = bytes(range(256)) * 64          # 16 KiB


class FakeClient:
    """Implements the recordings contract the way a plugin would; records what core handed it."""

    def __init__(self, **caps):
        self.connected = True
        self.is_idle, self.is_printing = True, False
        self.caps = PrinterCapabilities(**caps)
        self.recordings = [
            PrinterRecording(id="dir/Benchy é.mp4", name="Benchy é.mp4", size=len(VIDEO), created_at="2026-12-01T10:00:00+00:00",
                             has_thumbnail=True, print_name="Benchy", print_seconds=3600),
            PrinterRecording(id="busy", name="busy.mp4", status="processing"),
        ]
        self.opened: list[tuple[str, str | None]] = []
        self.closed = 0
        self.deleted: list[str] = []
        self.list_error: Exception | None = None

    def get_capabilities(self):
        return self.caps

    def list_recordings(self):
        if self.list_error:
            raise self.list_error
        return list(self.recordings)

    def _track(self, s: RecordingStream) -> RecordingStream:
        inner, done = s.close, []

        def close():                             # counts streams released, however many times each is closed
            if not done:
                done.append(True)
                self.closed += 1
            inner()
        s.close = close
        return s

    def open_recording(self, recording_id, byte_range=None):
        self.opened.append((recording_id, byte_range))
        if recording_id == "busy":
            raise RecordingUnavailable("This timelapse is still being generated")
        if recording_id == "../x":
            raise ValueError("Invalid recording id: '../x'")
        if recording_id == "boom":
            raise ConnectionError("printer reset the connection")
        if recording_id == "page.mp4":
            return self._track(stream_bytes(b"<script>alert(1)</script>", byte_range, content_type="text/html",
                                            filename="page.mp4"))
        if recording_id != "dir/Benchy é.mp4":
            return None
        return self._track(stream_bytes(VIDEO, byte_range, content_type="video/mp4", filename="Benchy é.mp4"))

    def open_recording_thumbnail(self, recording_id):
        if recording_id == "html":
            return self._track(stream_bytes(b"<script>", content_type="text/html"))
        if recording_id == "svg":
            return self._track(stream_bytes(b"<svg onload=alert(1)>", content_type="image/svg+xml"))
        if recording_id != "dir/Benchy é.mp4":
            return None
        return self._track(stream_bytes(b"\xff\xd8thumb", content_type="image/jpeg"))

    def delete_recording(self, recording_id):
        self.deleted.append(recording_id)
        return recording_id == "dir/Benchy é.mp4"


@pytest_asyncio.fixture
async def pid(create_printer) -> int:
    return await create_printer(name="Atlas", printer_type="elegoo_centauri", connection_config={"ip_address": "192.0.2.1"})


RID = "dir/Benchy é.mp4"


async def test_listing_returns_the_plugins_recordings_and_delete_capability(client, pid):
    printer_manager._clients[pid] = FakeClient(recordings=True)
    body = (await client.get(f"/api/v1/printers/{pid}/recordings")).json()
    assert (body["printer_id"], body["printer_name"], body["can_delete"], body["error"], body["unavailable"]) == \
        (pid, "Atlas", False, None, None)
    assert body["recordings"][0] == {"id": RID, "name": "Benchy é.mp4", "size": len(VIDEO),
                                     "created_at": "2026-12-01T10:00:00+00:00", "status": "ready", "has_thumbnail": True,
                                     "print_name": "Benchy", "print_seconds": 3600}
    assert body["recordings"][1]["status"] == "processing"


async def test_routes_need_the_capability_and_a_connected_printer(client, pid):
    assert (await client.get(f"/api/v1/printers/{pid}/recordings")).status_code == 503
    printer_manager._clients[pid] = FakeClient()
    for url in ("recordings", "recordings/content?recording_id=x", "recordings/thumbnail?recording_id=x"):
        assert (await client.get(f"/api/v1/printers/{pid}/{url}")).status_code == 409, url
    assert (await client.delete(f"/api/v1/printers/{pid}/recordings", params={"recording_id": RID})).status_code == 409
    assert (await client.get("/api/v1/printers/999/recordings")).status_code == 404


async def test_unavailable_storage_is_a_note_and_a_failure_is_an_error(client, pid):
    fake = printer_manager._clients[pid] = FakeClient(recordings=True)
    fake.list_error = RecordingUnavailable("no timelapse storage")
    body = (await client.get(f"/api/v1/printers/{pid}/recordings")).json()
    assert (body["unavailable"], body["error"], body["recordings"]) == ("no timelapse storage", None, [])
    fake.list_error = RuntimeError("the printer did not answer")
    body = (await client.get(f"/api/v1/printers/{pid}/recordings")).json()
    assert body["unavailable"] is None and "did not answer" in body["error"]


async def test_merged_view_lists_capable_printers_and_isolates_failures(client, create_printer, pid, monkeypatch):
    other = await create_printer(name="Bolt", printer_type="elegoo_centauri", connection_config={"ip_address": "192.0.2.2"})
    slow = await create_printer(name="Crawl", printer_type="elegoo_centauri", connection_config={"ip_address": "192.0.2.3"})
    without = await create_printer(name="Dumb", printer_type="elegoo_centauri", connection_config={"ip_address": "192.0.2.4"})
    offline = await create_printer(name="Echo", printer_type="elegoo_centauri", connection_config={"ip_address": "192.0.2.5"})
    await create_printer(name="Fog", printer_type="elegoo_centauri", connection_config={"ip_address": "192.0.2.6"})  # no client
    printer_manager._clients[pid] = FakeClient(recordings=True)
    printer_manager._clients[other] = broken = FakeClient(recordings=True, recording_delete=True)
    broken.list_error = OSError("connection refused")
    printer_manager._clients[slow] = crawl = FakeClient(recordings=True)
    crawl.list_recordings = lambda: time.sleep(0.5) or []
    printer_manager._clients[without] = FakeClient()
    printer_manager._clients[offline] = down = FakeClient(recordings=True)
    down.connected = False
    import app.api.routes.printer_recordings as mod
    monkeypatch.setattr(mod, "_LIST_TIMEOUT_S", 0.1)

    entries = {e["printer_name"]: e for e in (await client.get("/api/v1/printers/recordings/all")).json()["printers"]}

    assert sorted(entries) == ["Atlas", "Bolt", "Crawl", "Echo"]    # Dumb has no recordings capability; Fog no client to ask
    assert len(entries["Atlas"]["recordings"]) == 2 and entries["Atlas"]["error"] is None
    assert "connection refused" in entries["Bolt"]["error"] and entries["Bolt"]["can_delete"] is True
    assert entries["Crawl"]["error"] == "Timed out listing recordings"
    assert entries["Echo"]["error"] == "Printer not connected"


async def test_content_streams_the_exact_bytes_inline(client, pid):
    fake = printer_manager._clients[pid] = FakeClient(recordings=True)
    resp = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": RID})
    assert resp.status_code == 200 and resp.content == VIDEO
    assert resp.headers["content-type"] == "video/mp4" and resp.headers["content-length"] == str(len(VIDEO))
    assert resp.headers["accept-ranges"] == "bytes"
    assert resp.headers["content-disposition"] == "inline; filename=\"Benchy _.mp4\"; filename*=UTF-8''Benchy%20%C3%A9.mp4"
    assert fake.opened == [(RID, None)] and fake.closed == 1             # the id reached the plugin verbatim; upstream released


async def test_download_is_an_attachment(client, pid):
    printer_manager._clients[pid] = FakeClient(recordings=True)
    resp = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": RID, "download": "true"})
    assert resp.content == VIDEO and resp.headers["content-disposition"].startswith("attachment; filename=")


async def test_a_range_is_passed_through_and_answered_with_206(client, pid):
    fake = printer_manager._clients[pid] = FakeClient(recordings=True)
    resp = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": RID},
                            headers={"Range": "bytes=1000-1999"})
    assert resp.status_code == 206 and resp.content == VIDEO[1000:2000]
    assert (resp.headers["content-range"], resp.headers["content-length"]) == (f"bytes 1000-1999/{len(VIDEO)}", "1000")
    assert fake.opened[-1] == (RID, "bytes=1000-1999")


async def test_a_malformed_or_multi_range_is_ignored_and_the_whole_file_served(client, pid):
    fake = printer_manager._clients[pid] = FakeClient(recordings=True)
    for header in ("bytes=0-1,5-9", "items=0-5", "bytes=-", "bytes=abc", "bytes=0-1\r\nX: y"):
        resp = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": RID},
                                headers={"Range": header.replace("\r\n", " ")})
        assert resp.status_code == 200 and resp.content == VIDEO, header
        assert fake.opened[-1] == (RID, None), header


async def test_a_range_outside_the_file_is_416(client, pid):
    printer_manager._clients[pid] = FakeClient(recordings=True)
    resp = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": RID},
                            headers={"Range": f"bytes={len(VIDEO)}-"})
    assert resp.status_code == 416 and resp.headers["content-range"] == f"bytes */{len(VIDEO)}"


async def test_open_errors_map_to_statuses_the_user_can_act_on(client, pid):
    printer_manager._clients[pid] = FakeClient(recordings=True)
    url = f"/api/v1/printers/{pid}/recordings/content"
    busy = await client.get(url, params={"recording_id": "busy"})
    assert busy.status_code == 409 and "still being generated" in busy.json()["detail"]
    assert (await client.get(url, params={"recording_id": "nope"})).status_code == 404
    assert (await client.get(url, params={"recording_id": "../x"})).status_code == 422
    boom = await client.get(url, params={"recording_id": "boom"})
    assert boom.status_code == 502 and "reset the connection" in boom.json()["detail"]
    assert (await client.get(url)).status_code == 422                     # recording_id is required


async def test_thumbnail_serves_images_only(client, pid):
    fake = printer_manager._clients[pid] = FakeClient(recordings=True)
    url = f"/api/v1/printers/{pid}/recordings/thumbnail"
    resp = await client.get(url, params={"recording_id": RID})
    assert resp.status_code == 200 and resp.content == b"\xff\xd8thumb" and resp.headers["content-type"] == "image/jpeg"
    assert (await client.get(url, params={"recording_id": "nope"})).status_code == 404
    html = await client.get(url, params={"recording_id": "html"})        # a printer can't make Themis serve it a page
    assert html.status_code == 502 and fake.closed == 2
    svg = await client.get(url, params={"recording_id": "svg"})          # an SVG is an image that can run script
    assert svg.status_code == 502 and fake.closed == 3


async def test_content_that_is_not_video_is_only_ever_a_download(client, pid):
    printer_manager._clients[pid] = FakeClient(recordings=True)
    resp = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": "page.mp4"})
    assert resp.status_code == 200 and resp.headers["content-type"] == "application/octet-stream"
    assert resp.headers["content-disposition"].startswith("attachment;")
    assert "sandbox" in resp.headers["content-security-policy"]
    ok = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": RID})
    assert "sandbox" in ok.headers["content-security-policy"]


async def test_a_stream_that_opens_after_the_timeout_is_closed(client, pid, monkeypatch):
    import app.api.routes.printer_recordings as mod
    fake = printer_manager._clients[pid] = FakeClient(recordings=True)
    inner = fake.open_recording
    fake.open_recording = lambda rid, br=None: time.sleep(0.3) or inner(rid, br)
    monkeypatch.setattr(mod, "_OPEN_TIMEOUT_S", 0.05)
    resp = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": RID})
    assert resp.status_code == 502
    await wait_until(lambda: fake.closed == 1)                           # the late stream was released, not leaked


async def test_a_stream_whose_request_is_cancelled_while_opening_is_closed(pid):
    import asyncio

    import app.api.routes.printer_recordings as mod
    fake = FakeClient(recordings=True)
    inner = fake.open_recording
    task = asyncio.ensure_future(mod._open(fake, lambda: time.sleep(0.2) or inner(RID, None)))   # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    task.cancel()                                                        # the browser left before the printer answered
    with pytest.raises(asyncio.CancelledError):
        await task
    await wait_until(lambda: fake.closed == 1)


async def test_a_delete_the_printer_never_finishes_is_a_502(client, pid, monkeypatch):
    import app.api.routes.printer_recordings as mod
    fake = printer_manager._clients[pid] = FakeClient(recordings=True, recording_delete=True)
    fake.delete_recording = lambda rid: time.sleep(0.3) or True
    monkeypatch.setattr(mod, "_DELETE_TIMEOUT_S", 0.05)
    resp = await client.delete(f"/api/v1/printers/{pid}/recordings", params={"recording_id": RID})
    assert resp.status_code == 502 and "in time" in resp.json()["detail"]


async def test_a_206_without_content_range_is_refused(client, pid):
    fake = printer_manager._clients[pid] = FakeClient(recordings=True)
    inner = fake.open_recording

    def no_range(rid, br=None):
        s = inner(rid, "bytes=0-9")
        s.content_range = None
        return s
    fake.open_recording = no_range
    resp = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": RID})
    assert resp.status_code == 502 and fake.closed == 1


async def test_a_zero_suffix_range_is_ignored(client, pid):
    fake = printer_manager._clients[pid] = FakeClient(recordings=True)
    resp = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": RID},
                            headers={"Range": "bytes=-0"})
    assert resp.status_code == 200 and fake.opened[-1] == (RID, None)


async def test_delete_needs_its_own_capability_and_reports_the_plugins_answer(client, pid):
    fake = printer_manager._clients[pid] = FakeClient(recordings=True)
    assert (await client.delete(f"/api/v1/printers/{pid}/recordings", params={"recording_id": RID})).status_code == 409
    fake.caps = PrinterCapabilities(recordings=True, recording_delete=True)
    ok = await client.delete(f"/api/v1/printers/{pid}/recordings", params={"recording_id": RID})
    assert ok.status_code == 200 and ok.json() == {"ok": True} and fake.deleted == [RID]
    assert (await client.delete(f"/api/v1/printers/{pid}/recordings", params={"recording_id": "other"})).status_code == 502

    def fail(rid):
        raise fake.delete_error
    fake.delete_recording = fail
    fake.delete_error = RecordingUnavailable("no timelapse storage")
    assert (await client.delete(f"/api/v1/printers/{pid}/recordings", params={"recording_id": RID})).status_code == 409
    fake.delete_error = ConnectionError("reset")
    gone = await client.delete(f"/api/v1/printers/{pid}/recordings", params={"recording_id": RID})
    assert gone.status_code == 502 and "reset" in gone.json()["detail"]


async def test_range_not_satisfiable_without_a_known_size_has_no_content_range(client, pid):
    fake = printer_manager._clients[pid] = FakeClient(recordings=True)

    def raise_416(recording_id, byte_range=None):
        raise RangeNotSatisfiable(None)
    fake.open_recording = raise_416
    resp = await client.get(f"/api/v1/printers/{pid}/recordings/content", params={"recording_id": RID},
                            headers={"Range": "bytes=5-"})
    assert resp.status_code == 416 and "content-range" not in resp.headers
