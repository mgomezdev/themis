"""The Bambu plugin owns its camera feeds: RTSP via ffmpeg (BIZ-251), and the P1/A1 JPEG port (BIZ-451)."""
import asyncio
import ssl
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.plugins.bambu import camera
from app.plugins.bambu.client import BambuMQTTClient
from app.services.abstract_printer_client import CameraUnavailable
from tests.virtual_printers import fake_bambu_camera

_SOI, _EOI = b"\xff\xd8", b"\xff\xd9"
SPAWN = "app.plugins.bambu.camera.asyncio.create_subprocess_exec"
EXE = "app.plugins.bambu.camera.get_ffmpeg_executable"
RTSP = "rtsps://cam/live"


def _proc(stdout=b"", returncode=0, communicate=None):
    proc = MagicMock()
    proc.returncode = returncode
    proc.communicate = communicate or AsyncMock(return_value=(stdout, b""))
    proc.kill = MagicMock()
    proc.wait = AsyncMock()
    return proc


def _stream_proc(chunks):
    it = iter(chunks)

    async def read(n):
        return next(it, b"")

    proc = MagicMock()
    proc.stdout.read = read
    proc.returncode = None
    proc.kill = MagicMock()
    proc.wait = AsyncMock()
    return proc


async def test_grab_rtsp_frame_runs_ffmpeg_for_one_mjpeg_frame_and_returns_its_stdout():
    from app.plugins.bambu.camera import grab_rtsp_frame
    proc = _proc(stdout=_SOI + b"frame" + _EOI)
    with patch(SPAWN, new=AsyncMock(return_value=proc)) as spawn, patch(EXE, return_value="/opt/ffmpeg"):
        frame = await grab_rtsp_frame(RTSP)
    assert frame == _SOI + b"frame" + _EOI
    assert spawn.call_args.args == ("/opt/ffmpeg", "-rtsp_transport", "tcp", "-i", RTSP,
                                    "-vframes", "1", "-f", "image2", "-vcodec", "mjpeg", "pipe:1")


@pytest.mark.parametrize("stdout, returncode", [(b"partial", 1), (b"", 0)])
async def test_grab_rtsp_frame_fails_on_a_nonzero_exit_or_empty_output(stdout, returncode):
    from app.plugins.bambu.camera import grab_rtsp_frame
    with patch(SPAWN, new=AsyncMock(return_value=_proc(stdout=stdout, returncode=returncode))):
        with pytest.raises(ValueError, match=rf"ffmpeg RTSP grab failed \(exit {returncode}\)"):
            await grab_rtsp_frame(RTSP)


async def test_grab_rtsp_frame_kills_a_hung_ffmpeg_and_reports_the_timeout():
    from app.plugins.bambu.camera import grab_rtsp_frame

    async def hang():
        await asyncio.sleep(30)

    proc = _proc(returncode=None, communicate=hang)
    with patch(SPAWN, new=AsyncMock(return_value=proc)):
        with pytest.raises(ValueError, match="RTSP frame grab timed out"):
            await grab_rtsp_frame(RTSP, timeout=0.01)
    proc.kill.assert_called_once()
    proc.wait.assert_awaited()


async def test_grab_rtsp_frame_propagates_a_missing_ffmpeg_binary():
    from app.plugins.bambu.camera import grab_rtsp_frame
    with patch(SPAWN, new=AsyncMock(side_effect=FileNotFoundError("ffmpeg"))):
        with pytest.raises(FileNotFoundError):
            await grab_rtsp_frame(RTSP)


async def test_stream_rtsp_ffmpeg_yields_stdout_then_kills_the_process():
    from app.plugins.bambu.camera import stream_rtsp_ffmpeg
    proc = _stream_proc([b"ffmpeg_data"])
    with patch(SPAWN, new=AsyncMock(return_value=proc)), patch(EXE, return_value="ffmpeg"):
        chunks = [c async for c in stream_rtsp_ffmpeg(RTSP)]
    assert chunks == [b"ffmpeg_data"]
    proc.kill.assert_called_once()
    proc.wait.assert_called_once()


@pytest.mark.parametrize("found, expected", [("/usr/bin/ffmpeg", True), (None, False)])
def test_ffmpeg_available_reflects_which(found, expected):
    with patch(EXE, return_value="ffmpeg"), patch("app.plugins.bambu.camera.shutil.which", return_value=found) as which:
        assert camera.ffmpeg_available() is expected
    which.assert_called_once_with("ffmpeg")


# --- Bambu client overrides -------------------------------------------------
# An X1/P2/H2 serial (or one we do not know) means RTSP, built from ip + access code.

def _bambu():
    return BambuMQTTClient(ip_address="192.0.2.7", serial_number="S", access_code="1")


async def test_bambu_camera_stream_yields_the_rtsp_ffmpeg_chunks():
    c = _bambu()
    seen = []

    async def fake_stream(url):
        seen.append(url)
        yield b"a"
        yield b"b"

    with patch("app.plugins.bambu.camera.stream_rtsp_ffmpeg", fake_stream):
        chunks = [x async for x in c.camera_stream()]
    assert chunks == [b"a", b"b"]
    assert seen == [c.camera_rtsp_url]


async def test_bambu_camera_snapshot_grabs_an_rtsp_frame():
    c = _bambu()
    with patch("app.plugins.bambu.camera.grab_rtsp_frame", new=AsyncMock(return_value=b"jpg")) as grab:
        assert await c.camera_snapshot() == b"jpg"
    grab.assert_awaited_once_with(c.camera_rtsp_url)


@pytest.mark.parametrize("available, reason", [(False, "ffmpeg not available for RTSP streaming"), (True, None)])
def test_bambu_unavailable_reason_follows_ffmpeg_presence(available, reason):
    with patch("app.plugins.bambu.camera.ffmpeg_available", return_value=available):
        assert _bambu().camera_unavailable_reason() == reason


# --- P1/A1: JPEGs on port 6000 ----------------------------------------------

def _jpeg(name: str) -> bytes:
    return _SOI + name.encode() * 1000 + _EOI


OLD, ONE, TWO = _jpeg("old"), _jpeg("one"), _jpeg("two")


@pytest.fixture
async def cam(monkeypatch):
    async with fake_bambu_camera.VirtualBambuCamera([OLD, OLD, ONE, TWO]) as printer:
        fake_bambu_camera.install(monkeypatch, printer)
        yield printer


def _p1s(access_code="12345678"):
    return BambuMQTTClient(ip_address="127.0.0.1", serial_number="01P00A000000000", access_code=access_code)


@pytest.mark.parametrize("serial, rtsp", [
    ("01P00A1", False), ("01p00a1", False), ("01S00A1", False), ("03000A1", False), ("03900A1", False),
    ("00M00A1", True), ("22E00A1", True), ("09400A1", True), ("", True)])
def test_the_serial_number_decides_the_camera_protocol(serial, rtsp):
    c = BambuMQTTClient(ip_address="192.0.2.7", serial_number=serial, access_code="1")
    assert bool(c.camera_rtsp_url) is rtsp
    assert c.camera_configured


async def test_p1s_stream_logs_in_and_passes_on_live_frames_but_never_the_old_buffered_one(cam):
    frames = _p1s().camera_stream()
    assert [await anext(frames), await anext(frames)] == [ONE, TWO]
    await frames.aclose()
    assert cam.logins == [("bblp", "12345678")]
    await asyncio.wait_for(cam.closed.wait(), 5)                # the last viewer leaving frees the printer's camera


async def test_p1s_snapshot_is_a_live_frame_and_closes_the_connection(cam):
    assert await _p1s().camera_snapshot() == ONE
    await asyncio.wait_for(cam.closed.wait(), 5)


def test_p1s_camera_does_not_need_ffmpeg():
    with patch("app.plugins.bambu.camera.ffmpeg_available", return_value=False):
        assert _p1s().camera_unavailable_reason() is None


async def test_p1s_camera_explains_a_refused_login(cam):
    with pytest.raises(CameraUnavailable, match="Check the access code"):
        await _p1s(access_code="wrong").camera_snapshot()


async def test_p1s_camera_explains_an_unreachable_port(monkeypatch, cam):
    await cam.stop()
    with pytest.raises(CameraUnavailable, match="Could not reach the camera"):
        await _p1s().camera_snapshot()


async def test_p1s_camera_gives_up_on_a_silent_camera(monkeypatch, cam):
    monkeypatch.setattr(camera, "FRAME_TIMEOUT", 0.05)
    cam.frames = [OLD]
    with pytest.raises(CameraUnavailable, match="stopped sending"):
        await _p1s().camera_snapshot()


async def test_p1s_camera_refuses_a_nonsense_frame_length(monkeypatch, cam):
    monkeypatch.setattr(camera, "MAX_FRAME_BYTES", 10)
    with pytest.raises(CameraUnavailable, match="does not understand"):
        await _p1s().camera_snapshot()


async def test_p1s_snapshot_ends_when_the_camera_only_repeats_its_old_picture(monkeypatch, cam):
    monkeypatch.setattr(camera, "FRAME_TIMEOUT", 0.3)
    cam.frames, cam.repeat_every = [OLD], 0.02
    with pytest.raises(CameraUnavailable, match="same old picture"):
        await asyncio.wait_for(_p1s().camera_snapshot(), 10)
    await asyncio.wait_for(cam.closed.wait(), 5)


async def test_p1s_camera_does_not_blame_the_access_code_once_pictures_arrived(cam):
    cam.frames, cam.hang_up = [OLD, ONE], True
    frames = _p1s().camera_stream()
    assert await anext(frames) == ONE
    with pytest.raises(CameraUnavailable, match=r"closed the camera connection\.$"):
        await anext(frames)


async def test_p1s_camera_connects_over_tls(monkeypatch):
    connect = AsyncMock(side_effect=OSError("refused"))
    monkeypatch.setattr(camera.asyncio, "open_connection", connect)
    with pytest.raises(CameraUnavailable):
        await _p1s().camera_snapshot()
    connect.assert_awaited_once_with("127.0.0.1", 6000, ssl=camera._tls())


def test_the_camera_connection_is_encrypted_without_checking_the_self_signed_certificate():
    ctx = camera._tls()
    assert ctx is not None and ctx.verify_mode == ssl.CERT_NONE and ctx.check_hostname is False
