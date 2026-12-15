"""Moonraker `timelapse` root (moonraker-timelapse): the assumptions behind `MoonrakerClientBase.list_recordings/open_recording/
open_recording_thumbnail` and the `timelapse` side of `tests/virtual_printers/fake_moonraker.py`. Read-only.
https://moonraker.readthedocs.io/en/latest/web_api/#list-available-files, https://github.com/mainsail-crew/moonraker-timelapse"""
import httpx
import pytest

from app.plugins.snapmaker.client import SnapmakerExtendedClient


@pytest.fixture
def client(moonraker_cfg) -> SnapmakerExtendedClient:
    from urllib.parse import urlparse
    u = urlparse(moonraker_cfg["url"])
    return SnapmakerExtendedClient(ip_address=u.hostname, port=u.port or 7125, api_key=moonraker_cfg["api_key"])


def _listing(client) -> list[dict]:
    r = httpx.get(f"{client._http_base}/server/files/list", params={"root": "timelapse"}, headers=client._headers(), timeout=20)
    if r.status_code in (400, 404):
        pytest.skip(f"no `timelapse` root on this host (HTTP {r.status_code}: moonraker-timelapse not installed?)")
    r.raise_for_status()
    return r.json()["result"]


def test_timelapse_listing_shape(client):
    entries = _listing(client)
    print("timelapse root:", [(e.get("path"), e.get("size")) for e in entries][:10])
    for e in entries:
        assert isinstance(e["path"], str) and isinstance(e["size"], int) and isinstance(e["modified"], (int, float))
        assert e["modified"] > 1_000_000_000


def test_videos_come_with_a_same_stem_preview(client):
    recs = client.list_recordings()
    if not recs:
        pytest.skip("no timelapse videos yet")
    print("recordings:", [(r.id, r.has_thumbnail, r.print_name) for r in recs][:10])
    assert any(r.has_thumbnail for r in recs), "moonraker-timelapse should leave a <stem>.jpg preview next to its videos"


def test_a_recording_streams_with_byte_ranges(client):
    recs = client.list_recordings()
    if not recs:
        pytest.skip("no timelapse videos yet")
    stream = client.open_recording(recs[0].id, "bytes=0-15")
    assert stream is not None
    try:
        head = b"".join(stream.chunks)
    finally:
        stream.close()
    assert stream.status_code == 206 and stream.content_range and len(head) == 16, "Moonraker's file handler should honour Range"
    assert head[4:8] == b"ftyp" or recs[0].id.endswith((".mkv", ".webm")), f"not an MP4: {head!r}"
