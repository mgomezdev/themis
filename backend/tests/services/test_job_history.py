"""The job history store (BIZ-441): routed keys, write-once, hash checks, library isolation, legacy migration, plugins."""
from __future__ import annotations

import hashlib
import io
import os
import shutil
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.models import Job, SlicedVersion, UploadedFile
from app.services import job_history
from app.services.artifact_store import ArtifactExists, ArtifactIntegrityError, InvalidArtifactKey
from app.services.library_scanner import LibraryScanner, refresh_content_hash
from app.services.library_store import get_library_store, history_key


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@pytest.fixture
def library(tmp_path):
    lib = tmp_path / "library"
    lib.mkdir()
    with patch("app.config.get_library_dir", return_value=lib), \
         patch("app.config.get_filecache_dir", return_value=tmp_path / "filecache"):
        yield lib


# ── the routed store ──────────────────────────────────────────────────────────────────────────────────────────────

def test_a_history_key_is_written_to_the_job_history_store_never_the_library(tmp_path, library):
    store = get_library_store()
    info = store.put(history_key("slices/1/a.gcode"), io.BytesIO(b"G28"))
    assert info.key == "job-history:/slices/1/a.gcode" and info.sha256 == hashlib.sha256(b"G28").hexdigest()
    assert (tmp_path / "job-history" / "slices" / "1" / "a.gcode").read_bytes() == b"G28"
    assert not any(p.is_file() for p in library.rglob("*"))
    assert store.open(info.key).read() == b"G28" and store.stat(info.key).size == 3
    with store.materialize(info.key) as path:
        assert path.read_bytes() == b"G28"


def test_a_history_file_is_written_once(library):
    store = get_library_store()
    key = history_key("packs/1/p.3mf")
    store.put(key, io.BytesIO(b"one"))
    with pytest.raises(ArtifactExists):
        store.put(key, io.BytesIO(b"two"))
    with pytest.raises(ArtifactExists):
        store.put(key, io.BytesIO(b"two"), overwrite=True)         # not even on request
    other = history_key("packs/2/p.3mf")
    store.put(other, io.BytesIO(b"x"))
    with pytest.raises(ArtifactExists):
        store.move(other, key, overwrite=True)
    assert store.open(key).read() == b"one"


def test_nothing_moves_between_the_library_and_the_job_history(library):
    store = get_library_store()
    store.put("Prints/a.gcode", io.BytesIO(b"lib"))
    store.put(history_key("slices/1/b.gcode"), io.BytesIO(b"hist"))
    with pytest.raises(InvalidArtifactKey):
        store.move("Prints/a.gcode", history_key("slices/1/a.gcode"))
    with pytest.raises(InvalidArtifactKey):
        store.move(history_key("slices/1/b.gcode"), "Prints/b.gcode")


def test_listing_the_library_never_lists_history_files_even_when_the_library_holds_the_data_dir(tmp_path):
    """A library configured as the data dir itself still never shows the job history folder as library files."""
    with patch("app.config.get_library_dir", return_value=tmp_path), \
         patch("app.config.get_job_history_dir", return_value=tmp_path / "job-history"):
        (tmp_path / "job-history").mkdir(exist_ok=True)
        store = get_library_store()
        store.put("Prints/a.stl", io.BytesIO(b"solid"))
        store.put(history_key("slices/1/b.gcode"), io.BytesIO(b"G28"))
        assert [i.key for i in store.list()] == ["Prints/a.stl"]
        assert [i.key for i in store.list(history_key("slices"))] == ["job-history:/slices/1/b.gcode"]


# ── library isolation ─────────────────────────────────────────────────────────────────────────────────────────────

async def _history_row(session_factory, data: bytes = b"G28\n", key: str = "slices/1/saved.gcode") -> int:
    info = get_library_store().put(history_key(key), io.BytesIO(data))
    async with session_factory() as s:
        row = UploadedFile(original_filename=key.rpartition("/")[2], relative_path=info.key, folder="/job-history:/slices/1",
                           size_bytes=info.size, content_hash=info.sha256, mtime=info.mtime, plates=[], uploaded_at=_now())
        s.add(row)
        await s.commit()
        return row.id


async def test_rescanning_or_wiping_the_library_never_touches_history_files(session_factory, tmp_path, library):
    store = get_library_store()
    store.put("Prints/model.stl", io.BytesIO(b"solid m\nendsolid\n"))
    hid = await _history_row(session_factory)
    async with session_factory() as s:
        await LibraryScanner(s, library, tmp_path / "filecache", library_store=store).scan()

    shutil.rmtree(library)                       # the library folder is wiped (or replaced)
    library.mkdir()
    async with session_factory() as s:
        summary = await LibraryScanner(s, library, tmp_path / "filecache", library_store=get_library_store()).scan()
        row = await s.get(UploadedFile, hid)
        assert row is not None and row.missing is False and summary["removed"] == 1      # only the model went
    assert get_library_store().open(row.relative_path).read() == b"G28\n"


async def test_a_scan_leaves_a_history_row_alone_even_when_its_file_is_gone(session_factory, tmp_path, library):
    """The scan reconciles the library only: a lost history file is the integrity check's to report, never a scan's
    to delete or flag missing (BIZ-441)."""
    hid = await _history_row(session_factory)
    (tmp_path / "job-history" / "slices" / "1" / "saved.gcode").unlink()
    async with session_factory() as s:
        summary = await LibraryScanner(s, library, tmp_path / "filecache", library_store=get_library_store()).scan()
        row = await s.get(UploadedFile, hid)
        assert row is not None and row.missing is False and summary == {"added": 0, "moved": 0, "removed": 0, "missing": 0}


async def test_a_history_file_cannot_be_renamed_or_moved_and_is_not_listed(client, session_factory, library):
    hid = await _history_row(session_factory)
    r = await client.patch(f"/api/v1/files/{hid}", json={"folder": "/Prints"})
    assert r.status_code == 409
    assert hid not in [f["id"] for f in (await client.get("/api/v1/files")).json()]
    async with session_factory() as s:
        assert (await s.get(UploadedFile, hid)).relative_path == "job-history:/slices/1/saved.gcode"


async def test_a_library_upload_with_the_same_bytes_is_a_new_library_file(client, session_factory, library):
    """Upload dedup only looks at library files: a history file is never handed back as the upload's row."""
    hid = await _history_row(session_factory, data=b"G28\n")
    r = await client.post("/api/v1/files/upload", files={"file": ("a.gcode", b"G28\n")}, data={"folder": "/"})
    assert r.status_code == 201, r.text
    assert r.json()["id"] != hid and (library / "a.gcode").read_bytes() == b"G28\n"


# ── integrity ────────────────────────────────────────────────────────────────────────────────────────────────────

async def test_a_history_file_changed_outside_themis_is_flagged_not_rehashed(session_factory, tmp_path, library):
    hid = await _history_row(session_factory)
    path = tmp_path / "job-history" / "slices" / "1" / "saved.gcode"
    path.write_bytes(b"M104 S999\n")
    async with session_factory() as s:
        row = await s.get(UploadedFile, hid)
        saved_hash = row.content_hash
        assert await refresh_content_hash(row, get_library_store()) is True
        assert (row.damaged, row.content_hash) == (True, saved_hash)          # the saved hash stays the truth


async def test_check_compares_the_whole_file_even_when_size_and_mtime_match(session_factory, tmp_path, library):
    hid = await _history_row(session_factory, data=b"AAAA")
    path = tmp_path / "job-history" / "slices" / "1" / "saved.gcode"
    st = path.stat()
    path.write_bytes(b"BBBB")
    os.utime(path, (st.st_atime, st.st_mtime))                                 # same size, same mtime
    async with session_factory() as s:
        row = await s.get(UploadedFile, hid)
        assert await job_history.check(s, row) is False and row.damaged is True


# ── plugins ──────────────────────────────────────────────────────────────────────────────────────────────────────

async def test_a_plugin_writes_per_job_outputs_to_the_job_history_only(tmp_path, library):
    from app.plugins.host import plugin_host
    ctx = plugin_host.context_for("timelapse")
    stored = await ctx.job_history.put(7, "../../evil name.mp4", b"frames")
    assert stored.key == "jobs/7/plugins/timelapse/evil name.mp4"
    assert stored.sha256 == hashlib.sha256(b"frames").hexdigest()
    assert (tmp_path / "job-history" / stored.key).read_bytes() == b"frames"
    again = await ctx.job_history.put(7, "evil name.mp4", b"more")             # never replaces the first
    assert again.key == "jobs/7/plugins/timelapse/evil name (2).mp4"
    assert ctx.job_history.read_blocking(stored.key, stored.sha256) == b"frames"
    (tmp_path / "job-history" / stored.key).write_bytes(b"edited")
    with pytest.raises(ArtifactIntegrityError):
        ctx.job_history.read_blocking(stored.key, stored.sha256)
    assert not any(p.is_file() for p in library.rglob("*"))
    assert not (tmp_path / "data" / "plugin-data" / "timelapse").exists()


# ── legacy migration ─────────────────────────────────────────────────────────────────────────────────────────────

async def test_migration_moves_packs_saved_slices_and_closeouts_out_of_the_library(session_factory, tmp_path, library):
    pack_bytes, gcode_bytes, svg = b"PK-pack", b"G28 saved\n", b"<svg/>"
    (library / "Job Pack 3MFs" / "4").mkdir(parents=True)
    (library / "Job Pack 3MFs" / "4" / "pack.3mf").write_bytes(pack_bytes)
    (library / "Prints").mkdir()
    (library / "Prints" / "model.3mf").write_bytes(b"model")
    (library / "Prints" / "model - PLA.gcode").write_bytes(gcode_bytes)
    closeout = tmp_path / "data" / "closeout" / "jobs" / "1" / "closeout.svg"
    closeout.parent.mkdir(parents=True)
    closeout.write_bytes(svg)

    def row(rel, data, **kw):
        st = (library / rel).stat()
        return UploadedFile(original_filename=rel.rpartition("/")[2], relative_path=rel, folder="/" + rel.rpartition("/")[0],
                            size_bytes=st.st_size, mtime=st.st_mtime, content_hash=hashlib.sha256(data).hexdigest(),
                            plates=[], uploaded_at=_now(), **kw)
    async with session_factory() as s:
        pack, model, saved = row("Job Pack 3MFs/4/pack.3mf", pack_bytes, pack_recipe_hash="r"), \
            row("Prints/model.3mf", b"model"), row("Prints/model - PLA.gcode", gcode_bytes)
        s.add_all([pack, model, saved])
        await s.flush()
        job = Job(uploaded_file_id=pack.id, plate_number=1, queue_position=1.0, status="complete", created_at=_now(),
                  updated_at=_now(), plate_closeout={"objects": {}, "snapshot": True})
        s.add(job)
        await s.flush()
        s.add(SlicedVersion(file_id=saved.id, source_file_id=model.id, source_content_hash="h", plate_number=1,
                            machine_preset="M", process_preset="P", filament_presets=[], artifact_kind="gcode",
                            cache_key="k", created_at=_now()))
        await s.commit()
        ids = (pack.id, model.id, saved.id, job.id)

    with patch("app.config.get_app_data_dir", return_value=tmp_path / "data"):
        done = await job_history.migrate_legacy(session_factory)
        again = await job_history.migrate_legacy(session_factory)              # idempotent

    assert done == {"packs": 1, "slices": 1, "closeouts": 1} and again == {"packs": 0, "slices": 0, "closeouts": 0}
    async with session_factory() as s:
        pack, model, saved, job = (await s.get(UploadedFile, ids[0]), await s.get(UploadedFile, ids[1]),
                                   await s.get(UploadedFile, ids[2]), await s.get(Job, ids[3]))
        assert pack.relative_path == "job-history:/packs/4/pack.3mf" and job.uploaded_file_id == pack.id
        assert saved.relative_path == f"job-history:/slices/{model.id}/model - PLA.gcode"
        assert model.relative_path == "Prints/model.3mf"                          # source material stays
        assert (pack.content_hash, saved.content_hash) == (hashlib.sha256(pack_bytes).hexdigest(),
                                                           hashlib.sha256(gcode_bytes).hexdigest())
        version = (await s.execute(select(SlicedVersion))).scalar_one()
        assert (version.file_id, version.source_file_id) == (saved.id, model.id)  # the cache link is intact
        assert job.plate_closeout["snapshot_key"] == "jobs/1/closeout/1.svg"
    store = get_library_store()
    assert store.open(pack.relative_path).read() == pack_bytes and store.open(saved.relative_path).read() == gcode_bytes
    assert not (library / "Job Pack 3MFs").exists() and not (library / "Prints" / "model - PLA.gcode").exists()
    assert (tmp_path / "job-history" / "jobs" / "1" / "closeout" / "1.svg").read_bytes() == svg and not closeout.exists()


async def test_migration_leaves_a_file_edited_since_it_was_indexed_where_it_is(session_factory, tmp_path, library):
    (library / "Job Pack 3MFs" / "4").mkdir(parents=True)
    (library / "Job Pack 3MFs" / "4" / "pack.3mf").write_bytes(b"edited")
    async with session_factory() as s:
        s.add(UploadedFile(original_filename="pack.3mf", relative_path="Job Pack 3MFs/4/pack.3mf", folder="/Job Pack 3MFs/4",
                           content_hash=hashlib.sha256(b"original").hexdigest(), plates=[], uploaded_at=_now()))
        await s.commit()
    with patch("app.config.get_app_data_dir", return_value=tmp_path / "data"):
        assert (await job_history.migrate_legacy(session_factory))["packs"] == 0
    async with session_factory() as s:
        assert (await s.execute(select(UploadedFile.relative_path))).scalar_one() == "Job Pack 3MFs/4/pack.3mf"
    assert (library / "Job Pack 3MFs" / "4" / "pack.3mf").read_bytes() == b"edited"


async def test_a_closeout_migration_interrupted_before_its_commit_does_not_append_twice(session_factory, tmp_path, library):
    """A crash after the copy but before the commit/delete: the re-run finds the copy (same bytes) instead of adding 2.svg."""
    from app.services import plate_closeout
    closeout = tmp_path / "data" / "closeout" / "jobs" / "1" / "closeout.svg"
    closeout.parent.mkdir(parents=True)
    closeout.write_bytes(b"<svg/>")
    plate_closeout.put_snapshot(1, b"<svg/>")                                   # the interrupted run's copy
    with patch("app.config.get_app_data_dir", return_value=tmp_path / "data"):
        assert (await job_history.migrate_legacy(session_factory))["closeouts"] == 1
    assert sorted(p.name for p in (tmp_path / "job-history" / "jobs" / "1" / "closeout").iterdir()) == ["1.svg"]
    assert not closeout.exists()


async def test_a_migration_rerun_reuses_the_copy_of_a_row_indexed_without_a_hash(session_factory, tmp_path, library):
    (library / "Job Pack 3MFs" / "4").mkdir(parents=True)
    (library / "Job Pack 3MFs" / "4" / "pack.3mf").write_bytes(b"PK")
    get_library_store().put(history_key("packs/4/pack.3mf"), io.BytesIO(b"PK"))   # an interrupted run's copy
    async with session_factory() as s:
        s.add(UploadedFile(original_filename="pack.3mf", relative_path="Job Pack 3MFs/4/pack.3mf", folder="/Job Pack 3MFs/4",
                           content_hash=None, plates=[], uploaded_at=_now()))
        await s.commit()
    with patch("app.config.get_app_data_dir", return_value=tmp_path / "data"):
        assert (await job_history.migrate_legacy(session_factory))["packs"] == 1
    async with session_factory() as s:
        row = (await s.execute(select(UploadedFile))).scalar_one()
        assert (row.relative_path, row.content_hash) == ("job-history:/packs/4/pack.3mf", hashlib.sha256(b"PK").hexdigest())
    assert [p.name for p in (tmp_path / "job-history" / "packs" / "4").iterdir()] == ["pack.3mf"]


# ── library operations never reach the history ───────────────────────────────────────────────────────────────────

async def test_a_history_file_cannot_be_deleted_from_the_library(client, session_factory, tmp_path, library):
    hid = await _history_row(session_factory)
    r = await client.delete(f"/api/v1/files/{hid}")
    assert r.status_code == 409
    async with session_factory() as s:
        row = await s.get(UploadedFile, hid)
        assert row is not None and row.missing is False
    assert (tmp_path / "job-history" / "slices" / "1" / "saved.gcode").read_bytes() == b"G28\n"


async def _model_with_history_version(session_factory, library, *, damaged=False) -> tuple[int, int]:
    (library / "model.3mf").write_bytes(b"model")
    hid = await _history_row(session_factory)
    async with session_factory() as s:
        model = UploadedFile(original_filename="model.3mf", relative_path="model.3mf", folder="/", content_hash="m",
                             plates=[], uploaded_at=_now())
        s.add(model)
        await s.flush()
        s.add(SlicedVersion(file_id=hid, source_file_id=model.id, source_content_hash="m", plate_number=1,
                            machine_preset="M", process_preset="P", filament_presets=[], artifact_kind="gcode",
                            cache_key="k", created_at=_now()))
        (await s.get(UploadedFile, hid)).damaged = damaged
        await s.commit()
        return model.id, hid


@pytest.mark.parametrize("versions", ["", "?versions=delete", "?versions=keep"])
async def test_deleting_a_model_keeps_its_saved_slices_in_the_job_history(client, session_factory, tmp_path, library,
                                                                          versions):
    model_id, hid = await _model_with_history_version(session_factory, library)
    r = await client.delete(f"/api/v1/files/{model_id}{versions}")   # no 409 asking about them, and `delete` skips them
    assert r.status_code == 200, r.text
    assert r.json()["deleted_versions"] == []
    async with session_factory() as s:
        assert (await s.get(UploadedFile, hid)) is not None
        version = (await s.execute(select(SlicedVersion))).scalar_one()
        assert version.file_id == hid and version.source_file_id is None
    assert (tmp_path / "job-history" / "slices" / "1" / "saved.gcode").read_bytes() == b"G28\n"
    assert not (library / "model.3mf").exists()


async def test_a_damaged_saved_slice_is_not_offered_as_a_cached_version(client, session_factory, library):
    model_id, _ = await _model_with_history_version(session_factory, library, damaged=True)
    r = await client.get(f"/api/v1/files/{model_id}/sliced-versions")
    assert r.status_code == 200 and r.json() == []
    async with session_factory() as s:
        (await s.execute(select(UploadedFile).where(UploadedFile.damaged.is_(True)))).scalar_one().damaged = False
        await s.commit()
    assert len((await client.get(f"/api/v1/files/{model_id}/sliced-versions")).json()) == 1


@pytest.mark.parametrize("folder", ["/job-history:/slices/12", "job-history:", "./job-history:/slices/12",
                                    "a/../job-history:", "/./job-history:", "Job-History:/x"])
async def test_the_reserved_history_prefix_is_never_a_library_folder(client, session_factory, tmp_path, library, folder):
    r = await client.post("/api/v1/files/upload", files={"file": ("x.gcode", b"G28\n")}, data={"folder": folder})
    assert r.status_code == 400
    assert (await client.post("/api/v1/files/folders", json={"path": folder})).status_code == 400
    assert not (tmp_path / "job-history" / "slices").exists()
    async with session_factory() as s:
        assert (await s.execute(select(UploadedFile))).scalars().all() == []


async def test_a_library_folder_named_like_the_prefix_is_not_scanned_into_rows(session_factory, tmp_path, library):
    (library / "job-history:").mkdir()
    (library / "job-history:" / "x.gcode").write_bytes(b"G28\n")
    for _ in range(2):
        async with session_factory() as s:
            await LibraryScanner(s, library, tmp_path / "filecache", library_store=get_library_store()).scan()
    async with session_factory() as s:
        assert (await s.execute(select(UploadedFile))).scalars().all() == []
