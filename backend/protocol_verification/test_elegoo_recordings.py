"""Elegoo SDCP print history + timelapse files: the assumptions behind `ElegooCentauriClient.list_recordings/open_recording/
open_recording_thumbnail` and `tests/virtual_printers/fake_sdcp.py` (SDCP V3.0.0, Cmd 320 / 321). Read-only.

Unverified on hardware when written: whether `TimeLapseVideoUrl` / `Thumbnail` are absolute URLs or paths (the client accepts
both and pins them to the printer), and whether the mainboard's HTTP server honours `Range` (seeking degrades, playback works)."""
import time

import pytest

from app.plugins.elegoo_centauri.client import ElegooCentauriClient, _Cmd


@pytest.fixture(scope="module")
def client(elegoo_cfg):
    c = ElegooCentauriClient(ip_address=elegoo_cfg["host"], port=elegoo_cfg["port"])
    c.connect()
    deadline = time.time() + 15
    while not c.connected and time.time() < deadline:
        time.sleep(0.25)
    if not c.connected:
        pytest.fail("could not connect to the printer's SDCP websocket")
    time.sleep(1.5)                      # let the first status frame deliver the mainboard id
    yield c
    c.disconnect()


def _details(client) -> list[dict]:
    ok, resp = client._send_with_response(_Cmd.GET_HISTORY, {})
    assert ok, "printer did not ack Cmd 320 (history)"
    ids = resp.get("HistoryData")
    assert isinstance(ids, list) and all(isinstance(i, str) for i in ids), f"HistoryData should be a list of task ids: {resp}"
    if not ids:
        pytest.skip("the printer has no print history yet")
    ok, resp = client._send_with_response(_Cmd.GET_HISTORY_DETAIL, {"Id": ids[:20]})
    assert ok, "printer did not ack Cmd 321 (task details)"
    return resp.get("HistoryDetailList") or []


def test_history_detail_fields_the_client_reads(client):
    details = _details(client)
    assert details, "Cmd 321 returned no HistoryDetailList for ids Cmd 320 listed"
    for d in details:
        print("task:", {k: d.get(k) for k in ("TaskId", "TaskName", "BeginTime", "EndTime", "TimeLapseVideoStatus",
                                              "TimeLapseVideoUrl", "Thumbnail")})
        assert isinstance(d.get("TaskId"), str) and d["TaskId"]
        assert d.get("TimeLapseVideoStatus") in (0, 1, 2, 3, 4), f"unknown TimeLapseVideoStatus: {d.get('TimeLapseVideoStatus')!r}"
        assert isinstance(d.get("BeginTime"), (int, float)) and isinstance(d.get("EndTime"), (int, float))


def test_task_ids_are_ones_the_client_accepts(client):
    from app.plugins.elegoo_centauri.client import _TASK_ID_FORBIDDEN
    for d in _details(client):
        assert len(d["TaskId"]) <= 128 and not set(d["TaskId"]) & _TASK_ID_FORBIDDEN, f"task id the client would refuse: {d['TaskId']!r}"


def test_a_ready_timelapse_downloads_as_video(client):
    ready = [d for d in _details(client) if d.get("TimeLapseVideoStatus") == 1]
    if not ready:
        pytest.skip("no finished timelapse in the recent history (print something with timelapse on)")
    print("video URL as reported:", ready[0].get("TimeLapseVideoUrl"))
    stream = client.open_recording(ready[0]["TaskId"], "bytes=0-15")
    assert stream is not None, "the reported timelapse URL answered 404"
    try:
        head = b"".join(stream.chunks)[:16]
    finally:
        stream.close()
    print("status:", stream.status_code, "content-type:", stream.content_type, "range honoured:", stream.status_code == 206)
    assert head[4:8] == b"ftyp" or head[:4] == b"RIFF", f"expected an MP4 (or AVI) header, got {head!r}"


def test_a_reported_thumbnail_is_an_image(client):
    with_thumb = [d for d in _details(client) if d.get("Thumbnail")]
    if not with_thumb:
        pytest.skip("no history entry reports a Thumbnail")
    print("thumbnail as reported:", with_thumb[0]["Thumbnail"])
    stream = client.open_recording_thumbnail(with_thumb[0]["TaskId"])
    assert stream is not None, "the reported thumbnail answered 404"
    try:
        head = b"".join(stream.chunks)[:8]
    finally:
        stream.close()
    assert head[:2] == b"\xff\xd8" or head[:4] == b"\x89PNG", f"not a JPEG/PNG: {head!r}"
