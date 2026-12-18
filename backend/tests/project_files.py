"""Minimal project inputs (an STL, plate-numbered 3MFs) and a one-STL project created through the API."""
import io
import zipfile
from unittest.mock import patch

from tests.conftest import slice_info_xml


def _make_stl_bytes() -> bytes:
    return b"solid part\nendsolid"


def _make_3mf_bytes(plate_count: int = 1) -> bytes:
    """Minimal .3mf (zip) with plate thumbnails so _parse_plate_nums returns correct IDs."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(1, plate_count + 1):
            zf.writestr(f"Metadata/plate_{i}.png", b"\x89PNG\r\n\x1a\n")
    return buf.getvalue()


async def _setup_project_with_stl(client, tmp_path) -> tuple[int, int]:
    """Create a project, upload an STL, add it as a project item. Returns (project_id, file_id)."""
    lib = tmp_path / "library"
    lib.mkdir(exist_ok=True)
    (tmp_path / "filecache").mkdir(exist_ok=True)

    with (
        patch("app.config.get_library_dir", return_value=lib),
        patch("app.config.get_filecache_dir", return_value=tmp_path / "filecache"),
    ):
        proj_resp = await client.post("/api/v1/projects", json={"name": "Test Pack"})
        assert proj_resp.status_code == 201
        project_id = proj_resp.json()["id"]

        upload_resp = await client.post(
            "/api/v1/files/upload",
            files={"file": ("part.stl", _make_stl_bytes(), "application/octet-stream")},
        )
        assert upload_resp.status_code == 201
        file_id = upload_resp.json()["id"]

        item_resp = await client.post(
            f"/api/v1/projects/{project_id}/items",
            json={"file_id": file_id, "quantity": 1},
        )
        assert item_resp.status_code == 201

    return project_id, file_id


def _two_plate_3mf(tag: str = "a") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("Metadata/slice_info.config", date_time=(2026, 1, 1, 0, 0, 0)), slice_info_xml([(1, 60, 5.0), (2, 60, 5.0)]))
        for n in (1, 2):
            zf.writestr(zipfile.ZipInfo(f"Metadata/plate_{n}.png", date_time=(2026, 1, 1, 0, 0, 0)), b"\x89PNG")
        zf.writestr(zipfile.ZipInfo("Metadata/tag.txt", date_time=(2026, 1, 1, 0, 0, 0)), tag)
    return buf.getvalue()
