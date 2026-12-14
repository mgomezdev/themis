"""BIZ-415 over HTTP: download a full backup, stage it for restore, scheduled-backup settings and a run now."""
import io
import zipfile

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.routes import backups as backups_route
from app.auth import SCOPES
from app.main import app
from app.models import ApiKey
from app.services import full_backup
from app.services.api_key_service import generate_key, hash_key


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    data, library = tmp_path / "data", tmp_path / "data" / "library"
    library.mkdir(parents=True)
    (library / "a.stl").write_bytes(b"solid")
    monkeypatch.setattr(backups_route, "data_dir", lambda: data)
    monkeypatch.setattr(backups_route, "library_dir", lambda: library)
    return data, library


@pytest.fixture
async def admin(client, session_factory):
    """A signed-in admin: download and restore are admin-session only (`client` holds a plain full-scope API key)."""
    raw, prefix = generate_key()
    async with session_factory() as s:
        s.add(ApiKey(name="admin session", key_prefix=prefix, key_hash=hash_key(raw), scopes=sorted(SCOPES), enabled=True,
                     created_at="2026-01-01T00:00:00", admin_session=True))
        await s.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers={"X-Api-Key": raw}) as c:
        yield c


async def test_every_backup_action_refuses_a_plain_api_key(client, dirs):
    assert (await client.get("/api/v1/backups/archive")).status_code == 403
    assert (await client.put("/api/v1/backups/config", json={"enabled": True})).status_code == 403
    assert (await client.post("/api/v1/backups/run")).status_code == 403
    assert (await client.delete("/api/v1/backups/restore")).status_code == 403
    assert (await client.get("/api/v1/backups")).json()["enabled"] is False      # the refused change wasn't made
    assert (await client.post("/api/v1/backups/restore", files={"file": ("b.zip", b"x", "application/zip")})).status_code == 403


async def test_download_then_restore_is_staged_for_the_next_start(admin, client, dirs, create_printer):
    data, _ = dirs
    await create_printer(name="Atlas")
    r = await admin.get("/api/v1/backups/archive", params={"include_library": "true"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert {"manifest.json", "db/themis.db", "library/a.stl"} <= set(z.namelist())

    r = await admin.post("/api/v1/backups/restore", files={"file": ("b.zip", r.content, "application/zip")})
    assert r.status_code == 200, r.text
    assert r.json()["restart_required"] is True and r.json()["manifest"]["format"] == 1
    listed = (await client.get("/api/v1/backups")).json()
    assert listed["pending_restore"]["schema_version"] == full_backup.schema_version()
    assert (await admin.delete("/api/v1/backups/restore")).status_code == 204
    assert (await client.get("/api/v1/backups")).json()["pending_restore"] is None


async def test_a_bad_archive_is_refused(admin, dirs):
    r = await admin.post("/api/v1/backups/restore", files={"file": ("b.zip", b"not a zip", "application/zip")})
    assert r.status_code == 422 and "Not a Themis backup" in r.json()["detail"]


async def test_schedule_settings_and_run_now(admin, client, dirs):
    data, _ = dirs
    body = (await client.get("/api/v1/backups")).json()
    assert (body["enabled"], body["interval_hours"], body["keep"], body["folder"], body["backups"]) == (False, 24, 7, None, [])
    assert body["effective_folder"] == str(data / "backups")
    # the removed credentials option is refused, not silently ignored, and nothing is changed
    assert (await admin.put("/api/v1/backups/config", json={"enabled": True, "include_credentials": True})).status_code == 422
    assert (await client.get("/api/v1/backups")).json()["enabled"] is False
    r = await admin.put("/api/v1/backups/config", json={"enabled": True, "keep": 3, "include_library": False})
    assert r.status_code == 200 and (r.json()["enabled"], r.json()["keep"], r.json()["include_library"]) == (True, 3, False)
    assert "include_credentials" not in r.json()                        # no setting puts credentials in a backup
    assert (await admin.put("/api/v1/backups/config", json={"folder": "relative/dir"})).status_code == 422
    r = await admin.post("/api/v1/backups/run")
    assert r.status_code == 200, r.text
    assert r.json()["include_library"] is False
    body = (await client.get("/api/v1/backups")).json()
    assert len(body["backups"]) == 1 and body["last_run_at"] and body["last_error"] is None


async def test_a_stored_archive_holding_credentials_is_flagged(client, dirs):
    """An archive an older Themis made with credentials in plain text is listed with a flag, so it can be deleted."""
    import json
    data, _ = dirs
    folder = data / "backups"
    folder.mkdir(parents=True)
    for name, creds in (("themis-backup-old.zip", True), ("themis-backup-new.zip", False)):
        with zipfile.ZipFile(folder / name, "w") as z:
            z.writestr("manifest.json", json.dumps({"format": 1, "schema_version": 95, "created_at": "t", "include_library": True,
                                                    "include_credentials": creds, "max_file_mb": 0}))
    listed = {b["name"]: b["holds_credentials"] for b in (await client.get("/api/v1/backups")).json()["backups"]}
    assert listed == {"themis-backup-old.zip": True, "themis-backup-new.zip": False}
