"""An STL's thumbnail, saved by a person from the 3D view (BIZ-445): one picture, replaced each time, kept while the model is the same."""
import os
from unittest.mock import patch

import pytest

from app import config
from app.api.routes import files as files_route
from app.services.artifact_store import ArtifactStoreError, LocalDiskArtifactStore

PNG = b"\x89PNG\r\n\x1a\n"
RESCAN = "/api/v1/files/rescan"


@pytest.fixture(autouse=True)
def lib(tmp_path, monkeypatch):
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(config, "get_library_dir", lambda: library)
    monkeypatch.setattr(config, "get_filecache_dir", lambda: tmp_path / "filecache")
    return library


async def _upload(client, name="foot.stl", content=b"foot", folder="/A") -> int:
    r = await client.post("/api/v1/files/upload", files={"file": (name, content)}, data={"folder": folder})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _save(client, fid: int, png: bytes):
    return await client.post(f"/api/v1/files/{fid}/thumbnail", files={"file": ("view.png", png, "image/png")})


async def _url(client, fid: int) -> str | None:
    return next(f for f in (await client.get("/api/v1/files")).json() if f["id"] == fid)["thumbnail_url"]


async def _picture(client, fid: int) -> bytes:
    r = await client.get(await _url(client, fid))
    assert r.status_code == 200
    return r.content


def _pictures(tmp_path) -> list[bytes]:
    return [p.read_bytes() for p in (tmp_path / "filecache").rglob("*.png")]


async def test_a_saved_view_replaces_the_one_before_and_leaves_nothing_of_it(client, tmp_path):
    fid = await _upload(client)
    first = (await _save(client, fid, PNG + b"1")).json()
    assert first["thumbnail_url"] == await _url(client, fid) and await _picture(client, fid) == PNG + b"1"
    second = (await _save(client, fid, PNG + b"2")).json()
    assert second["thumbnail_url"] != first["thumbnail_url"]                 # or the browser goes on showing the old one
    assert await _picture(client, fid) == PNG + b"2" and _pictures(tmp_path) == [PNG + b"2"]
    assert (await client.get(first["thumbnail_url"])).status_code == 404


async def test_saving_the_same_view_again_keeps_it(client, tmp_path):
    fid = await _upload(client)
    for _ in range(2):
        assert (await _save(client, fid, PNG)).status_code == 200
    assert await _picture(client, fid) == PNG


async def test_a_view_is_saved_though_the_old_picture_cannot_be_removed(client):
    fid = await _upload(client)
    await _save(client, fid, PNG + b"1")
    with patch.object(LocalDiskArtifactStore, "delete", side_effect=ArtifactStoreError("busy")):
        assert (await _save(client, fid, PNG + b"2")).status_code == 200
    assert await _picture(client, fid) == PNG + b"2"


@pytest.mark.parametrize("name, body, status", [("a.stl", b"GIF89a", 422), ("a.gcode", PNG, 422), ("a.stl", PNG + b"x" * 100, 413)])
async def test_what_is_not_a_picture_of_an_stl_is_refused(client, tmp_path, monkeypatch, name, body, status):
    monkeypatch.setattr(files_route, "MAX_THUMBNAIL_BYTES", 50)
    fid = await _upload(client, name, b"G28\n")
    assert (await _save(client, fid, body)).status_code == status
    assert await _url(client, fid) is None and _pictures(tmp_path) == []


async def test_an_unknown_or_lost_file_takes_no_thumbnail(client, lib):
    assert (await _save(client, 999, PNG)).status_code == 404
    fid = await _upload(client)
    (lib / "A" / "foot.stl").unlink()
    await client.post(RESCAN)
    assert (await _save(client, fid, PNG)).status_code == 409


@pytest.mark.parametrize("content, kept", [(b"foot", True), (b"another model", False)])
async def test_a_rescan_keeps_the_view_while_the_model_is_the_same(client, lib, content, kept):
    fid = await _upload(client)
    await _save(client, fid, PNG)
    path = lib / "A" / "foot.stl"
    path.write_bytes(content)
    os.utime(path, (1, 1))                                                   # touched: the scan reads it again
    await client.post(RESCAN)
    assert (await _url(client, fid) is not None) is kept
    if kept:
        assert await _picture(client, fid) == PNG


async def _repaired(client, lib, content: bytes, *, view_of_file: bytes | None) -> int:
    """A lost foot.stl with a saved view, repaired with another file of `content`."""
    lost = await _upload(client, "foot.stl", b"foot", "/A")
    await _save(client, lost, PNG + b"lost")
    other = await _upload(client, "other.stl", content, "/B")
    if view_of_file:
        await _save(client, other, view_of_file)
    (lib / "A" / "foot.stl").unlink()
    await client.post(RESCAN)
    r = await client.post(f"/api/v1/files/{lost}/repair", json={"file_id": other})
    assert r.status_code == 200, r.text
    return lost


@pytest.mark.parametrize("content, view_of_file, shown", [
    (b"foot", None, PNG + b"lost"),                  # the same model: its view still fits
    (b"foot", PNG + b"file", PNG + b"file"),
    (b"another model", PNG + b"file", PNG + b"file"),
    (b"another model", None, None),                  # a picture of a model that is gone
])
async def test_a_repaired_file_shows_a_view_of_the_model_it_is_now(client, lib, tmp_path, content, view_of_file, shown):
    fid = await _repaired(client, lib, content, view_of_file=view_of_file)
    if shown is None:
        assert await _url(client, fid) is None
    else:
        assert await _picture(client, fid) == shown
    assert _pictures(tmp_path) == ([shown] if shown else [])


@pytest.mark.parametrize("gone", ["the model edited since", "the picture"])
async def test_a_repair_goes_through_without_a_view_that_no_longer_fits_or_is_gone(client, lib, tmp_path, gone):
    lost, other = await _upload(client, "foot.stl", b"foot", "/A"), await _upload(client, "other.stl", b"other", "/B")
    await _save(client, other, PNG)
    (lib / "A" / "foot.stl").unlink()
    await client.post(RESCAN)
    if gone == "the picture":
        for p in (tmp_path / "filecache").rglob("*.png"):
            p.unlink()
    else:
        (lib / "B" / "other.stl").write_bytes(b"edited after its picture was saved")   # and not scanned yet
    r = await client.post(f"/api/v1/files/{lost}/repair", json={"file_id": other})
    assert r.status_code == 200, r.text
    assert await _url(client, lost) is None and _pictures(tmp_path) == []
