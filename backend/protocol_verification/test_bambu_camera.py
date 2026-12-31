"""P1/A1 camera assumptions behind `app/plugins/bambu/camera.py`: the :6000 login, the frame header, and the buffered first picture.
Read-only. The printer serves few viewers at once: close other apps that show the camera first."""
import asyncio
import os

import pytest

from app.plugins.bambu import camera


@pytest.fixture
def jpeg_port_cfg(bambu_cfg):
    if not camera.uses_jpeg_port(os.environ.get("THEMIS_VERIFY_BAMBU_SERIAL") or ""):
        pytest.skip("set THEMIS_VERIFY_BAMBU_SERIAL to the serial number of a P1 or A1 printer")
    return bambu_cfg


def test_the_camera_port_sends_whole_live_jpegs(jpeg_port_cfg):
    async def read(count: int) -> list[bytes]:
        frames = camera.stream_jpeg_port(jpeg_port_cfg["host"], jpeg_port_cfg["access_code"])
        try:
            return [await anext(frames) for _ in range(count)]
        finally:
            await frames.aclose()

    got = asyncio.run(read(2))
    print("frame sizes:", [len(f) for f in got])
    assert all(f.startswith(b"\xff\xd8") and f.endswith(b"\xff\xd9") for f in got)
    assert got[0] != got[1], "live frames should differ (sensor noise)"
