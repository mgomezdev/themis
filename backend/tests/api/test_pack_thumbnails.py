"""A generated pack's per-plate renders become its plates' previews, like an uploaded 3MF's."""
from unittest.mock import patch

import pytest

from app.models import UploadedFile
from tests.conftest import make_3mf_bytes
from tests.fake_providers import FakeProjectConstructor

pytestmark = pytest.mark.usefixtures("fixed_groups")


async def test_a_generated_packs_plate_preview_is_served(client, upload_3mf, create_printer, session_factory, tmp_path):
    printer = await create_printer(name="A")
    pid = (await client.post("/api/v1/projects", json={"name": "Previews"})).json()["id"]
    fid = await upload_3mf(filename="a.stl", data=b"solid a\nendsolid\n")
    await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": fid, "quantity": 1})
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.config.get_filecache_dir", return_value=tmp_path / "filecache"), \
         patch("app.api.routes.projects.get_project_constructor",
               return_value=FakeProjectConstructor(output=make_3mf_bytes())):
        r = await client.post(f"/api/v1/projects/{pid}/generate",
                              json={"eligible_printer_ids": [printer], "process_preset": "0.20mm"})
        assert r.status_code == 200, r.text
        job = r.json()["jobs"][0]
        details = (await client.get(f"/api/v1/jobs/{job['id']}/details")).json()
        async with session_factory() as s:
            pack_id = (await s.get(UploadedFile, details["file"]["id"])).id
        key = details["plate"]["thumbnail_path"]
        assert key == f"{pack_id}/thumbnails/plate_1.png"
        shown = await client.get(f"/api/v1/files/{pack_id}/thumbnails/plate_1.png")
    assert shown.status_code == 200 and shown.content == b"\x89PNG"


async def test_a_reused_pack_stored_without_previews_gets_them(client, upload_3mf, create_printer, session_factory, tmp_path):
    printer = await create_printer(name="A")
    pid = (await client.post("/api/v1/projects", json={"name": "Again"})).json()["id"]
    fid = await upload_3mf(filename="a.stl", data=b"solid a\nendsolid\n")
    await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": fid, "quantity": 1})
    body = {"eligible_printer_ids": [printer], "process_preset": "0.20mm"}
    constructor = FakeProjectConstructor(output=make_3mf_bytes())
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.config.get_filecache_dir", return_value=tmp_path / "filecache"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=constructor):
        first = (await client.post(f"/api/v1/projects/{pid}/generate", json=body)).json()["jobs"][0]
        pack_id = (await client.get(f"/api/v1/jobs/{first['id']}/details")).json()["file"]["id"]
        async with session_factory() as s:
            pack = await s.get(UploadedFile, pack_id)
            pack.plates = [{"plate_number": 1, "thumbnail_path": None}]     # as an earlier version stored it
            await s.commit()
        again = await client.post(f"/api/v1/projects/{pid}/generate", json=body)
        assert again.status_code == 200, again.text
    assert len(constructor.calls) == 1                                       # reused, not packed again
    async with session_factory() as s:
        assert (await s.get(UploadedFile, pack_id)).plates == [
            {"plate_number": 1, "thumbnail_path": f"{pack_id}/thumbnails/plate_1.png"}]
