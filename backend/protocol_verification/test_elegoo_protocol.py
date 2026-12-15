"""Elegoo SDCP envelope, status and command-result assumptions behind `ElegooCentauriClient` (and `fake_sdcp.VirtualSdcp`).

Read-only unless marked. Not covered here, pending a capture on a real printer (BIZ-425): the `sdcp/error` topic, a stop
deferred during bed calibration, the start-print refusal codes 1-7, and whether a `LightStatus` without `RgbLight` resets
the accent colour.
"""
import time

import pytest

from app.plugins.elegoo_centauri.client import ElegooCentauriClient, _Cmd
from app.services.abstract_printer_client import CommandRejected


@pytest.fixture(scope="module")
def client(elegoo_cfg):
    c = ElegooCentauriClient(ip_address=elegoo_cfg["host"], port=elegoo_cfg["port"])
    c.connect()
    deadline = time.time() + 15
    while not c.connected and time.time() < deadline:
        time.sleep(0.25)
    if not c.connected:
        pytest.fail("could not connect to the printer's SDCP websocket")
    time.sleep(1.5)                      # let the first status frame and the attributes arrive
    yield c
    c.disconnect()


def test_a_response_is_matched_to_its_request_and_carries_ack_0(client):
    """The client strips a trailing \\x01 from the echoed RequestID and reads the ack at Data.Data.Ack / Data.Ack / Data.Result."""
    reply = client._call(_Cmd.GET_STATUS, {})
    print("GET_STATUS reply:", reply)
    assert reply is not None, "no response matched the request (RequestID echo or ack location differs)"
    assert reply.ack == 0 and not reply.error


def test_status_frame_shape(client):
    """derive_print_state reads Status.CurrentStatus (a list of ints) and Status.PrintInfo.Status (an int); the light
    command reads LightStatus.SecondLight and, when present, RgbLight [r, g, b]."""
    client.request_status_update()
    time.sleep(1.0)
    raw = client.state.raw
    status = raw.get("Status", raw) if isinstance(raw, dict) else {}
    print("status frame:", status)
    codes = status.get("CurrentStatus")
    assert isinstance(codes, list) and all(isinstance(c, int) for c in codes), f"CurrentStatus: {codes!r}"
    pi = status.get("PrintInfo") or {}
    assert isinstance(pi.get("Status"), int), f"PrintInfo.Status: {pi.get('Status')!r}"
    light = status.get("LightStatus") or {}
    assert "SecondLight" in light, f"LightStatus: {light!r}"
    rgb = light.get("RgbLight")
    assert rgb is None or (isinstance(rgb, list) and len(rgb) == 3), f"RgbLight: {rgb!r}"
    assert client.state.mainboard_id, "no MainboardID learned from the attributes"


def test_enabling_the_video_stream_answers_with_its_url(client):
    """Cmd 386 Enable 1 answers with Data.VideoUrl (the client falls back to port 3031 only when it does not)."""
    client._pending_video_url = None
    try:
        url = client.start_video_stream()
        print("video url:", url, "| answered by the printer:", client._pending_video_url)
        assert client._pending_video_url, "Cmd 386 was not answered with a VideoUrl"
        assert url.startswith("http")
    finally:
        client.stop_video_stream()


def test_pausing_an_idle_printer_is_refused_with_a_non_zero_ack(client, require_write):
    """A command the printer cannot carry out answers with a non-zero ack, which the client raises as CommandRejected.
    Writes (a pause command): only run with the printer idle."""
    if not client.is_idle:
        pytest.skip("printer is not idle")
    with pytest.raises(CommandRejected) as exc:
        client.pause_print()
    print("refusal:", exc.value)
    assert "code" in str(exc.value)
