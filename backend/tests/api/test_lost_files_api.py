"""Lost library files: a scan flags them, a person repairs or removes them. Also duplicates, and matching a file to its entry by checksum."""
import asyncio
import hashlib
import os
import shutil
import unicodedata
from pathlib import Path

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from app import config
from app.api.routes import files as files_route
from app.database import Base
from app.models import (
    FileLink, FileMachineEligibility, FileTag, Job, LibraryCatalogEntry, LibrarySourceRevision, Part, PartFile, PartWaiver, PrinterModelRecord,
    Project, ProjectItem, SlicedVersion, Tag, UploadedFile,
)
from app.services import lost_files
from app.services.artifact_store import ArtifactStoreError, LocalDiskArtifactStore
from app.services.library_scanner import LibraryScanner
from app.services.three_mf_parser import PlateInfo

RESCAN = "/api/v1/files/rescan"


@pytest.fixture(autouse=True)
def lib(tmp_path, monkeypatch):
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr(config, "get_library_dir", lambda: library)
    monkeypatch.setattr(config, "get_filecache_dir", lambda: tmp_path / "filecache")
    return library


async def _upload(client, name: str, content: bytes, folder="/A") -> int:
    r = await client.post("/api/v1/files/upload", files={"file": (name, content)}, data={"folder": folder})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _files(client, **params) -> dict[int, dict]:
    return {f["id"]: f for f in (await client.get("/api/v1/files", params=params)).json()}


async def _lost(client) -> dict[int, dict]:
    return {x["file"]["id"]: x for x in (await client.get("/api/v1/files/lost")).json()}


async def _repair(client, entry: int, file: int):
    return await client.post(f"/api/v1/files/{entry}/repair", json={"file_id": file})


async def _tag(session_factory, file_id: int, *names: str) -> None:
    async with session_factory() as s:
        for name in names:
            tag = (await s.execute(select(Tag).where(Tag.name == name))).scalar_one_or_none() or Tag(name=name)
            s.add(tag)
            await s.flush()
            s.add(FileTag(file_id=file_id, tag_id=tag.id))
        await s.commit()


def _version(file_id: int, source: int | None, source_hash: str = "", **over) -> SlicedVersion:
    return SlicedVersion(**{"file_id": file_id, "source_file_id": source, "source_content_hash": source_hash, "machine_preset": "M", "process_preset": "P",
                            "artifact_kind": "gcode", "cache_key": "k", "created_at": "t", **over})


def _job(file_id: int, status: str, **over) -> Job:
    return Job(uploaded_file_id=file_id, plate_number=1, status=status, created_at="t", updated_at="t", **over)


async def _make_lost(client, lib, *paths: str) -> None:
    for p in paths:
        (lib / p).unlink()
    await client.post(RESCAN)


# ---- the scan -------------------------------------------------------------------------------------------------------

async def test_a_vanished_file_nothing_uses_keeps_its_tags_and_gets_its_file_back_in_a_later_scan(client, lib, session_factory):
    fid = await _upload(client, "foot.stl", b"foot")
    await _tag(session_factory, fid, "PLA")
    await _make_lost(client, lib, "A/foot.stl")
    assert (await _files(client))[fid]["missing"] is True

    (lib / "B").mkdir()
    (lib / "B" / "foot v2.stl").write_bytes(b"foot")                                           # days later, somewhere else, by another name
    assert (await client.post(RESCAN)).json() == {"added": 0, "moved": 1, "missing": 0}
    (f,) = (await _files(client)).values()
    assert (f["id"], f["relative_path"], f["folder"], f["original_filename"], f["missing"]) == (fid, "B/foot v2.stl", "/B", "foot v2.stl", False)
    assert [t["name"] for t in f["tags"]] == ["PLA"]


async def test_a_model_that_is_away_for_a_scan_keeps_its_sliced_versions(client, lib, session_factory):
    model, sliced = await _upload(client, "foot.stl", b"foot"), await _upload(client, "foot.gcode", b"G28\n")
    async with session_factory() as s:
        s.add(_version(sliced, model))
        await s.commit()
    await _make_lost(client, lib, "A/foot.stl")
    async with session_factory() as s:
        assert (await s.execute(select(SlicedVersion.source_file_id))).scalars().all() == [model]


async def test_a_moved_copy_is_recognised_though_another_copy_has_the_same_content(client, lib):
    first, second = await _upload(client, "foot.stl", b"foot", "/A"), await _upload(client, "foot.stl", b"foot", "/B")
    for moved, was, now in ((first, "A", "C"), (second, "B", "D")):
        (lib / was / "foot.stl").rename(_in(lib, now) / "foot.stl")
        assert (await client.post(RESCAN)).json() == {"added": 0, "moved": 1, "missing": 0}
        assert (await _files(client))[moved]["folder"] == f"/{now}"


def _in(lib, folder: str):
    (lib / folder).mkdir(exist_ok=True)
    return lib / folder


async def test_of_several_lost_entries_with_the_same_content_the_one_with_the_name_gets_the_file(client, lib):
    left, right = await _upload(client, "left.stl", b"foot", "/A"), await _upload(client, "right.stl", b"foot", "/B")
    await _make_lost(client, lib, "A/left.stl", "B/right.stl")
    (_in(lib, "C") / "Right.stl").write_bytes(b"foot")
    await client.post(RESCAN)
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {left: True, right: False}


async def test_the_same_bytes_as_another_kind_of_file_are_not_the_lost_one(client, lib):
    fid = await _upload(client, "a.gcode", b"G28\n")
    await _make_lost(client, lib, "A/a.gcode")
    (lib / "A" / "a.stl").write_bytes(b"G28\n")
    assert (await client.post(RESCAN)).json() == {"added": 1, "moved": 0, "missing": 1}
    assert (await _files(client))[fid]["missing"] is True


async def test_a_lost_entry_goes_to_its_own_bytes_before_it_takes_what_is_at_its_old_path(client, lib):
    fid = await _upload(client, "foot.stl", b"foot")
    await _make_lost(client, lib, "A/foot.stl")
    (lib / "A" / "foot.stl").write_bytes(b"another foot")
    (_in(lib, "Z") / "foot.stl").write_bytes(b"foot")
    assert (await client.post(RESCAN)).json() == {"added": 1, "moved": 1, "missing": 0}
    assert (await _files(client))[fid]["folder"] == "/Z"


async def test_uploading_a_lost_file_to_another_folder_gives_it_back_to_its_entry(client, lib, session_factory):
    fid = await _upload(client, "foot.stl", b"foot")
    await _tag(session_factory, fid, "PLA")
    await _make_lost(client, lib, "A/foot.stl")
    assert await _upload(client, "base.stl", b"foot", "/B") == fid
    (f,) = (await _files(client)).values()
    assert (f["relative_path"], f["original_filename"], f["missing"], len(f["tags"])) == ("B/base.stl", "base.stl", False, 1)


async def test_an_upload_with_the_bytes_of_one_lost_file_at_the_place_of_another_goes_to_the_first(client, lib):
    a, b = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b", "/B")
    await _make_lost(client, lib, "A/a.stl", "B/b.stl")
    assert await _upload(client, "a.stl", b"b") == b
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {a: True, b: False}


async def test_a_scan_gives_a_file_at_a_lost_place_to_the_entry_with_its_bytes(client, lib):
    a, b = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b", "/B")
    await _make_lost(client, lib, "A/a.stl", "B/b.stl")
    (lib / "A" / "a.stl").write_bytes(b"b")
    assert (await client.post(RESCAN)).json() == {"added": 0, "moved": 1, "missing": 1}
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {a: True, b: False}


async def test_a_file_that_is_back_is_not_given_to_another_entry_with_the_same_bytes(client, lib):
    b, a = await _upload(client, "b.stl", b"x", "/B"), await _upload(client, "a.stl", b"x")
    await _make_lost(client, lib, "A/a.stl", "B/b.stl")
    (lib / "A" / "a.stl").write_bytes(b"x")
    os.utime(lib / "A" / "a.stl", (1, 1))
    assert (await client.post(RESCAN)).json() == {"added": 0, "moved": 0, "missing": 1}
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {a: False, b: True}


async def test_a_file_that_vanishes_during_a_scan_does_not_stop_it(client, lib, monkeypatch):
    a = await _upload(client, "a.stl", b"x")
    (lib / "A" / "a.stl").rename(lib.parent / "a.stl")
    await client.post(RESCAN)
    (lib.parent / "a.stl").rename(lib / "A" / "a.stl")                                         # back as it was, and gone again when its copy is read
    (lib / "B").mkdir()
    (lib / "B" / "copy.stl").write_bytes(b"x")
    real = LocalDiskArtifactStore.sha256

    def reading(self, key):
        digest = real(self, key)
        (lib / "A" / "a.stl").unlink(missing_ok=True)
        return digest
    monkeypatch.setattr(LocalDiskArtifactStore, "sha256", reading)
    r = await client.post(RESCAN)
    assert (r.status_code, r.json()) == (200, {"added": 0, "moved": 1, "missing": 0})
    assert {i: f["relative_path"] for i, f in (await _files(client)).items()} == {a: "B/copy.stl"}


async def test_a_scan_finds_every_lost_files_own_bytes_before_it_gives_any_entry_others(client, lib):
    a, c = await _upload(client, "a.stl", b"x"), await _upload(client, "c.stl", b"z")
    await _make_lost(client, lib, "A/a.stl", "A/c.stl")
    (lib / "A" / "a.stl").write_bytes(b"another")
    (lib / "A" / "c.stl").write_bytes(b"x")
    assert (await client.post(RESCAN)).json() == {"added": 1, "moved": 1, "missing": 1}
    files = await _files(client)
    assert (files[a]["relative_path"], files[a]["missing"], files[c]["missing"]) == ("A/c.stl", False, True)


@pytest.mark.parametrize("by_scan", [True, False])
async def test_a_file_at_a_lost_place_is_that_entrys_even_when_a_deleted_one_had_its_bytes(client, lib, session_factory, by_scan):
    a, b = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b", "/B")
    async with session_factory() as s:
        s.add(_job(b, "complete"))
        await s.commit()
    await client.delete(f"/api/v1/files/{b}")
    await _make_lost(client, lib, "A/a.stl")
    if by_scan:
        (lib / "A" / "a.stl").write_bytes(b"b")
        assert (await client.post(RESCAN)).json() == {"added": 0, "moved": 0, "missing": 0}
    else:
        assert await _upload(client, "a.stl", b"b") == a
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {a: False}


async def test_empty_files_are_not_taken_for_each_other(client, lib):
    lost = await _upload(client, "a.stl", b"")
    await _make_lost(client, lib, "A/a.stl")
    (lib / "A" / "x.stl").write_bytes(b"")
    (lib / "A" / "y.stl").write_bytes(b"")
    assert (await client.post(RESCAN)).json() == {"added": 2, "moved": 0, "missing": 1}
    assert (await _lost(client))[lost]["suggestions"] == [] and (await client.get("/api/v1/files/duplicates")).json() == []


async def test_an_upload_never_takes_over_a_job_history_file(client, session_factory):
    async with session_factory() as s:
        history = UploadedFile(original_filename="foot.stl", relative_path="job-history:/packs/1/foot.stl", folder="/", plates=[], uploaded_at="t",
                               content_hash=hashlib.sha256(b"foot").hexdigest())
        s.add(history)
        await s.commit()
    assert await _upload(client, "foot.stl", b"foot") != history.id


async def test_one_file_that_cannot_be_read_does_not_stop_the_scan(client, lib, monkeypatch):
    changed, gone, parsed = [await _upload(client, n, n.encode()) for n in ("changed.stl", "gone.stl", "parsed.stl")]
    (lib / "A" / "parsed.stl").write_bytes(b"other")
    (lib / "A" / "changed.stl").write_bytes(b"three")
    (lib / "A" / "new.stl").write_bytes(b"new")
    (lib / "A" / "unhashed.stl").write_bytes(b"new too")
    (lib / "A" / "gone.stl").unlink()
    sha256, materialize = LocalDiskArtifactStore.sha256, LocalDiskArtifactStore.materialize

    def no_hash(self, key):
        if key in ("A/changed.stl", "A/unhashed.stl"):
            raise ArtifactStoreError("bad disk")
        return sha256(self, key)

    def no_read(self, key):
        if key in ("A/new.stl", "A/parsed.stl"):
            raise ArtifactStoreError("bad disk")
        return materialize(self, key)
    monkeypatch.setattr(LocalDiskArtifactStore, "sha256", no_hash)
    monkeypatch.setattr(LocalDiskArtifactStore, "materialize", no_read)
    assert (await client.post(RESCAN)).json() == {"added": 0, "moved": 0, "missing": 1}
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {changed: False, gone: True, parsed: False}
    assert (await _files(client))[parsed]["size_bytes"] == len("parsed.stl")

    monkeypatch.undo()                                                                         # readable again: nothing was half done
    monkeypatch.setattr(config, "get_library_dir", lambda: lib)
    monkeypatch.setattr(config, "get_filecache_dir", lambda: lib.parent / "filecache")
    assert (await client.post(RESCAN)).json() == {"added": 2, "moved": 0, "missing": 1}
    assert [(await _files(client))[i]["size_bytes"] for i in (changed, parsed)] == [5, 5]


# ---- a disk that ignores case -------------------------------------------------------------------------------------------

def _spelling(name: str) -> str:
    return unicodedata.normalize("NFC", name.casefold())


@pytest.fixture
def ignores_case(monkeypatch):
    """Windows and macOS disks: any spelling of a name finds the file."""
    real = LocalDiskArtifactStore._path

    def as_on_disk(self, key: str) -> Path:
        path = real(self, key)
        there = next((p for p in path.parent.glob("*") if _spelling(p.name) == _spelling(path.name)), None) if path.parent.is_dir() else None
        return there or path
    monkeypatch.setattr(LocalDiskArtifactStore, "_path", as_on_disk)


@pytest.mark.parametrize("content", [b"foot", b"foot, edited"])
async def test_a_name_that_only_changed_its_case_is_still_the_same_entry(client, lib, ignores_case, content):
    fid = await _upload(client, "Foot.stl", b"foot")
    (lib / "A" / "Foot.stl").rename(lib / "A" / "foot.stl")
    (lib / "A" / "foot.stl").write_bytes(content)
    assert (await client.post(RESCAN)).json() == {"added": 0, "moved": 1, "missing": 0}
    assert {i: (f["original_filename"], f["relative_path"], f["size_bytes"]) for i, f in (await _files(client)).items()} == {
        fid: ("foot.stl", "A/foot.stl", len(content))}


async def test_on_a_disk_that_minds_case_two_spellings_are_two_files(client, lib):
    lost = await _upload(client, "Foot.stl", b"foot")
    (lib / "A" / "Foot.stl").unlink()
    (lib / "A" / "foot.stl").write_bytes(b"another")
    assert (await client.post(RESCAN)).json() == {"added": 1, "moved": 0, "missing": 1}
    assert list(await _lost(client)) == [lost]


async def test_a_link_out_of_the_library_is_not_lost_next_to_another_spelling(client, lib):
    linked = await _upload(client, "Foot.stl", b"foot")
    (lib / "A" / "Foot.stl").rename(lib.parent / "nas.stl")
    (lib / "A" / "Foot.stl").symlink_to(lib.parent / "nas.stl")
    await _upload(client, "foot.stl", b"another")
    assert (await client.post(RESCAN)).json()["missing"] == 0
    assert (await _files(client))[linked]["missing"] is False


@pytest.mark.parametrize("now, was", [("foot.stl", "Foot.stl"), ("élan.stl", "Élan.stl"), ("\u00e9.stl", "e\u0301.stl")])
async def test_two_entries_for_one_file_are_not_duplicates_and_deleting_the_wrong_one_keeps_it(client, lib, session_factory, ignores_case, now, was):
    """What an older version left after such a rename."""
    real = await _upload(client, now, b"foot")
    async with session_factory() as s:
        other = UploadedFile(original_filename=was, relative_path=f"A/{was}", folder="/A", content_hash=hashlib.sha256(b"foot").hexdigest(),
                             size_bytes=4, mtime=(lib / "A" / now).stat().st_mtime, plates=[], uploaded_at="t")
        s.add(other)
        await s.commit()
    assert (await client.get("/api/v1/files/duplicates")).json() == []
    assert (await client.post(RESCAN)).json() == {"added": 0, "moved": 0, "missing": 1}
    assert list(await _lost(client)) == [other.id]
    assert (await client.delete(f"/api/v1/files/{other.id}")).status_code == 200
    assert (lib / "A" / now).read_bytes() == b"foot" and list(await _files(client)) == [real]


async def test_a_copy_that_went_since_the_last_scan_is_no_duplicate(client, lib):
    await _upload(client, "a.stl", b"foot")
    await _upload(client, "b.stl", b"foot", "/B")
    assert len((await client.get("/api/v1/files/duplicates")).json()) == 1
    (lib / "B" / "b.stl").unlink()
    r = await client.get("/api/v1/files/duplicates")
    assert (r.status_code, r.json()) == (200, [])


async def test_a_link_to_a_file_is_not_a_second_copy(client, lib):
    await _upload(client, "foot.stl", b"foot")
    (lib / "A" / "link.stl").symlink_to(lib / "A" / "foot.stl")
    await client.post(RESCAN)
    assert len(await _files(client)) == 2 and (await client.get("/api/v1/files/duplicates")).json() == []


# ---- removed on purpose ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("lost_first", [True, False])
async def test_a_file_a_person_deletes_is_not_lost_though_job_history_keeps_its_row(client, lib, session_factory, lost_first):
    fid = await _upload(client, "foot.stl", b"foot")
    await _tag(session_factory, fid, "PLA")
    async with session_factory() as s:
        part = Part(name="Foot", name_key="foot", created_at="t", updated_at="t", default_file_id=fid)
        s.add_all([part, _job(fid, "complete")])
        await s.flush()
        s.add(PartFile(part_id=part.id, file_id=fid, created_at="t"))
        await s.commit()
    if lost_first:
        await _make_lost(client, lib, "A/foot.stl")
        assert list(await _lost(client)) == [fid]

    assert (await client.delete(f"/api/v1/files/{fid}")).status_code == 200

    assert (await client.post(RESCAN)).json() == {"added": 0, "moved": 0, "missing": 0}
    assert (await _lost(client), await _files(client)) == ({}, {})
    assert (await client.get("/api/v1/files/dirs")).json()["count"] == (await client.get("/api/v1/files/tree")).json()["count"] == 0
    assert list(await _files(client, include_removed=True)) == [fid]                           # its name, for the job
    async with session_factory() as s:
        assert (await s.execute(select(Job.uploaded_file_id))).scalars().all() == [fid]
        assert [(await s.execute(select(c))).scalars().all() for c in (FileTag.file_id, PartFile.file_id, Part.default_file_id)] == [[], [], [None]]



@pytest.mark.parametrize("back", ["in place", "elsewhere", "uploaded"])
async def test_a_removed_file_that_comes_back_goes_on_with_its_job_history(client, lib, session_factory, back):
    fid = await _upload(client, "foot.stl", b"foot")
    async with session_factory() as s:
        s.add(_job(fid, "complete"))
        await s.commit()
    kept = shutil.copy2(lib / "A" / "foot.stl", lib.parent / "kept.stl")                       # with its time
    await client.delete(f"/api/v1/files/{fid}")
    if back == "uploaded":
        await _upload(client, "foot.stl", b"foot")
    else:
        shutil.copy2(kept, (lib / "A" if back == "in place" else _in(lib, "B")) / "foot.stl")
        await client.post(RESCAN)
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {fid: False}


async def test_a_lost_file_is_matched_before_one_that_was_removed(client, lib, session_factory):
    removed, lost = await _upload(client, "a.stl", b"foot", "/A"), await _upload(client, "b.stl", b"foot", "/B")
    async with session_factory() as s:
        s.add(_job(removed, "complete"))
        await s.commit()
    await client.delete(f"/api/v1/files/{removed}")
    await _make_lost(client, lib, "B/b.stl")
    (_in(lib, "C") / "a.stl").write_bytes(b"foot")
    await client.post(RESCAN)
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {lost: False}


@pytest.mark.parametrize("printed", [True, False])
async def test_removing_a_lost_entry_never_deletes_a_file_that_is_back(client, lib, session_factory, printed):
    """A drive that was away for a scan: everything on it is still listed as lost when it returns."""
    fid = await _upload(client, "foot.stl", b"foot")
    await _tag(session_factory, fid, "PLA")
    if printed:
        async with session_factory() as s:
            s.add(_job(fid, "complete"))
            await s.commit()
    (lib / "A").rename(lib.parent / "away")
    await client.post(RESCAN)
    (lib.parent / "away").rename(lib / "A")

    r = await client.delete(f"/api/v1/files/{fid}")

    assert (r.status_code, r.json()["detail"]) == (409, "foot.stl is back on the disk, so it is not lost any more. Nothing was removed")
    assert (lib / "A" / "foot.stl").read_bytes() == b"foot"
    f = (await _files(client))[fid]
    assert f["missing"] is False and [t["name"] for t in f["tags"]] == ["PLA"]


async def test_the_review_leaves_out_what_is_back_where_it_was(client, lib):
    back, other = await _upload(client, "foot.stl", b"foot"), await _upload(client, "arm.stl", b"arm")
    await _make_lost(client, lib, "A/foot.stl", "A/arm.stl")
    (lib / "A" / "foot.stl").write_bytes(b"foot")
    (lib / "A" / "arm.stl").write_bytes(b"not the arm")
    assert list(await _lost(client)) == [other]
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {back: False, other: True}


async def test_looking_for_what_is_back_holds_nobody_up(client, lib, session_factory, monkeypatch):
    """A drive with thousands of files returns: while they are read, a job must still be able to write its status."""
    ids = [await _upload(client, f"{n}.stl", n.encode(), "/NAS") for n in "abc"]
    (lib / "NAS").rename(lib.parent / "away")
    await client.post(RESCAN)
    (lib.parent / "away").rename(lib / "NAS")
    loop, real, written = asyncio.get_running_loop(), lost_files.fresh_content_hash, []

    async def someone_writes():
        async with session_factory() as s:
            await s.execute(text("PRAGMA busy_timeout = 50"))
            s.add(_job(ids[0], "complete"))
            await s.commit()

    def reading(store, key, *a):
        asyncio.run_coroutine_threadsafe(someone_writes(), loop).result(10)
        written.append(key)
        return real(store, key, *a)
    monkeypatch.setattr(lost_files, "fresh_content_hash", reading)
    assert await _lost(client) == {}
    assert len(written) == 3 and not any(f["missing"] for f in (await _files(client)).values())


@pytest.mark.parametrize("change", [{"relative_path": "A/z.stl"}, {"content_hash": "other"}, {"removed": True}])
async def test_an_entry_that_changes_while_the_disk_is_read_is_left_alone(client, lib, session_factory, monkeypatch, change):
    fid = await _upload(client, "a.stl", b"a")
    await _make_lost(client, lib, "A/a.stl")
    (lib / "A" / "a.stl").write_bytes(b"a")
    loop, real = asyncio.get_running_loop(), lost_files.fresh_content_hash

    async def changes():
        async with session_factory() as s:
            await s.execute(update(UploadedFile).values(**change))
            await s.commit()

    def reading(*a):
        asyncio.run_coroutine_threadsafe(changes(), loop).result(10)
        return real(*a)
    monkeypatch.setattr(lost_files, "fresh_content_hash", reading)
    await _lost(client)
    async with session_factory() as s:
        assert (await s.get(UploadedFile, fid)).missing is True


async def test_another_entrys_file_at_a_lost_place_is_not_read_for_each_look(client, lib, monkeypatch):
    lost, other = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b")
    await _make_lost(client, lib, "A/a.stl")
    (lib / "A" / "b.stl").rename(lib / "A" / "a.stl")
    await client.post(RESCAN)
    monkeypatch.setattr(LocalDiskArtifactStore, "sha256", lambda *a: pytest.fail("read the file"))
    assert list(await _lost(client)) == [lost] and (await _files(client))[other]["relative_path"] == "A/a.stl"


async def test_of_two_lost_entries_at_one_path_one_is_back(client, lib, session_factory):
    fid = await _upload(client, "foot.stl", b"foot")
    await _make_lost(client, lib, "A/foot.stl")
    async with session_factory() as s:
        twin = UploadedFile(original_filename="foot.stl", relative_path="A/foot.stl", folder="/A", content_hash=hashlib.sha256(b"foot").hexdigest(),
                            size_bytes=4, plates=[], uploaded_at="t", missing=True)
        s.add(twin)
        await s.commit()
    (lib / "A" / "foot.stl").write_bytes(b"foot")
    assert list(await _lost(client)) == [twin.id]
    assert (await client.delete(f"/api/v1/files/{twin.id}")).status_code == 200
    assert (lib / "A" / "foot.stl").exists() and list(await _files(client)) == [fid]


async def test_a_deleted_file_is_no_use_of_the_model_it_printed_but_its_prints_count(client, lib, session_factory):
    model, sliced = await _upload(client, "foot.stl", b"foot"), await _upload(client, "foot.gcode", b"G28\n")
    async with session_factory() as s:
        s.add_all([_job(sliced, "complete"), FileLink(sliced_file_id=sliced, model_file_id=model, created_at="t")])
        await s.commit()
    await client.delete(f"/api/v1/files/{sliced}")
    links = (await client.get(f"/api/v1/files/{model}/links")).json()
    assert ([(p["file_id"], p["removed"]) for p in links["printed_by"]], links["completed_jobs"]) == ([(sliced, True)], 1)
    await _make_lost(client, lib, "A/foot.stl")
    assert (await _lost(client))[model]["used_by"]["linked_files"] == 0


async def test_a_deleted_file_cannot_be_linked_to_a_part(client, session_factory):
    fid = await _upload(client, "foot.stl", b"foot")
    async with session_factory() as s:
        s.add(_job(fid, "complete"))
        await s.commit()
    await client.delete(f"/api/v1/files/{fid}")
    part = (await client.post("/api/v1/parts", json={"name": "Foot", "kind": "printed"})).json()["id"]
    assert (await client.put(f"/api/v1/parts/{part}/files", json={"files": [{"file_id": fid}]})).status_code == 422


# ---- the review -----------------------------------------------------------------------------------------------------

async def test_the_review_lists_lost_files_with_their_uses_and_what_they_could_be(client, lib, session_factory):
    lost, unused = await _upload(client, "Foot (2).stl", b"foot"), await _upload(client, "zz.stl", b"zz")
    gcode = await _upload(client, "foot.gcode", b"G28\n", "/S")
    twin = await _upload(client, "foot.stl", b"foot", "/B")
    newer = await _upload(client, "foot.stl", b"foot, edited", "/C")
    await _upload(client, "foot.3mf", b"foot", "/C")                                           # another kind: no suggestion
    async with session_factory() as s:
        project, part = Project(name="P", customer="", created_at="t", updated_at="t"), Part(name="Foot", name_key="foot", created_at="t", updated_at="t")
        s.add_all([project, part])
        await s.flush()
        s.add_all([_job(lost, "complete"), _job(lost, "complete"), PartFile(part_id=part.id, file_id=lost, created_at="t"), _version(gcode, lost),
                   *(ProjectItem(project_id=project.id, file_id=lost, quantity=1) for _ in range(2)),
                   FileLink(sliced_file_id=gcode, model_file_id=lost, created_at="t")])
        await s.commit()
    await _make_lost(client, lib, "A/Foot (2).stl", "A/zz.stl")

    review = await _lost(client)

    assert list(review) == [lost, unused]
    assert review[lost]["used_by"] == {"jobs": 2, "projects": 1, "parts": 1, "sliced_versions": 1, "linked_files": 1}
    assert [(s["file_id"], s["reason"]) for s in review[lost]["suggestions"]] == [(twin, "same_content"), (newer, "same_name")]
    assert review[unused]["used_by"] == dict.fromkeys(("jobs", "projects", "parts", "sliced_versions", "linked_files"), 0)
    assert review[unused]["suggestions"] == []


async def test_duplicates_are_files_with_the_same_content_at_several_paths(client, lib):
    small = [await _upload(client, "a.stl", b"x", f) for f in ("/A", "/B")]
    big = [await _upload(client, n, b"bigger", f) for n, f in (("b.stl", "/A"), ("c.stl", "/B"), ("d.stl", "/C"))]
    await _upload(client, "alone.stl", b"alone")
    gone = await _upload(client, "e.stl", b"x", "/C")
    await _make_lost(client, lib, "C/e.stl")

    groups = (await client.get("/api/v1/files/duplicates")).json()

    assert [(g["size_bytes"], [f["id"] for f in g["files"]]) for g in groups] == [(6, big), (1, small)]
    assert gone not in small and groups[0]["content_hash"] == hashlib.sha256(b"bigger").hexdigest()


# ---- repair ---------------------------------------------------------------------------------------------------------

def test_repair_deals_with_every_column_that_names_a_library_file():
    """A new foreign key to `uploaded_files` has to be sorted into one of the three lists, or a repair would lose what it says."""
    named = {c for t in Base.metadata.tables.values() for c in t.columns for fk in c.foreign_keys if fk.column.table.name == "uploaded_files"}
    handled = [c.property.columns[0] for c in (*lost_files.FOLLOWS, *lost_files.JOINS, *lost_files.OF_THE_BYTES)]
    assert set(handled) == named | {PartWaiver.__table__.c.file_id}                            # that one has no foreign key
    assert len(handled) == len(set(handled))


async def _everything_on(s, file_id: int, gcode: int, tag: str) -> None:
    """One of each thing that can hang on an STL."""
    t, project = Tag(name=tag), Project(name=tag, customer="", created_at="t", updated_at="t", result_file_id=file_id)
    entry = LibraryCatalogEntry(id=tag, provider_plugin_id="p", source_file_id=tag, source_url=tag, descriptor={}, last_seen_sweep="s",
                                updated_at="t", cached_file_id=file_id)
    s.add_all([t, project, entry])
    await s.flush()
    s.add_all([FileTag(file_id=file_id, tag_id=t.id), ProjectItem(project_id=project.id, file_id=file_id, quantity=1), _job(file_id, "complete"),
               _version(gcode, file_id, hashlib.sha256(b"foot").hexdigest()), FileLink(sliced_file_id=gcode, model_file_id=file_id, created_at="t"),
               LibrarySourceRevision(file_id=file_id, entry_id=tag, descriptor={}, downloaded_at="t")])


@pytest.mark.parametrize("content, revision", [(b"foot", "old"), (b"foot, edited", "new")])
async def test_a_repaired_entry_has_the_other_file_and_what_hung_on_both(client, lib, session_factory, content, revision):
    lost, file = await _upload(client, "foot.stl", b"foot"), await _upload(client, "foot new.stl", content, "/B")
    slices = [await _upload(client, f"{n}.gcode", n.encode(), "/S") for n in ("one", "two")]
    async with session_factory() as s:
        await _everything_on(s, lost, slices[0], "old")
        await _everything_on(s, file, slices[1], "new")
        part = Part(name="Foot", name_key="foot", created_at="t", updated_at="t", default_file_id=file)
        s.add(part)
        await s.flush()
        s.add_all([PartFile(part_id=part.id, file_id=i, created_at="t") for i in (lost, file)])
        await s.commit()
    await _make_lost(client, lib, "A/foot.stl")

    r = await _repair(client, lost, file)

    assert r.status_code == 200, r.text
    f = r.json()
    assert (f["id"], f["relative_path"], f["folder"], f["original_filename"], f["size_bytes"], f["missing"]) == (
        lost, "B/foot new.stl", "/B", "foot new.stl", len(content), False)
    assert (sorted(t["name"] for t in f["tags"]), f["sliced_version_count"], f["part_names"]) == (["new", "old"], 2, ["Foot"])
    assert set(await _files(client)) == {lost, *slices} and await _lost(client) == {}
    assert (await client.get(f"/api/v1/files/{lost}/download")).content == content
    assert (lib / "B" / "foot new.stl").read_bytes() == content
    changed = [v["source_changed"] for v in (await client.get(f"/api/v1/files/{lost}/sliced-versions")).json()]
    assert changed == [content != b"foot"] * 2
    async with session_factory() as s:
        for column, n in ((Job.uploaded_file_id, 2), (ProjectItem.file_id, 2), (Project.result_file_id, 2), (FileLink.model_file_id, 2),
                          (LibraryCatalogEntry.cached_file_id, 2), (PartFile.file_id, 1), (Part.default_file_id, 1)):
            assert (await s.execute(select(column))).scalars().all() == [lost] * n, column
        assert (await s.execute(select(LibrarySourceRevision.file_id, LibrarySourceRevision.entry_id))).all() == [(lost, revision)]
    assert (await client.post(RESCAN)).json() == {"added": 0, "moved": 0, "missing": 0}


@pytest.mark.parametrize("content, models, known", [(b"G28\n", ["old"], True), (b"G29\n", [], False)])
async def test_repaired_gcode_is_for_the_printers_of_its_bytes(client, lib, session_factory, content, models, known):
    lost, file = await _upload(client, "a.gcode", b"G28\n"), await _upload(client, "b.gcode", content, "/B")
    async with session_factory() as s:
        s.add(PrinterModelRecord(id="old", plugin_id="mock", manufacturer_id="m", model_id="one", display_name="One"))
        await s.flush()
        s.add_all([FileMachineEligibility(file_id=lost, model_uuid="old"), _job(lost, "queued", eligibility_confirmed=True),
                   _job(lost, "complete", eligibility_confirmed=True)])
        (await s.get(UploadedFile, lost)).eligibility_known = True
        await s.commit()
    await _make_lost(client, lib, "A/a.gcode")
    assert (await _repair(client, lost, file)).json()["eligibility"] == {"known": known, "model_uuids": models}
    async with session_factory() as s:                                                         # an unfinished job's yes was for the old bytes
        assert dict((await s.execute(select(Job.status, Job.eligibility_confirmed))).all()) == {"queued": known, "complete": True}


async def test_repaired_gcode_takes_the_printers_only_the_other_entry_knows(client, lib, session_factory):
    lost, file = await _upload(client, "a.gcode", b"G28\n"), await _upload(client, "b.gcode", b"G28\n", "/B")
    async with session_factory() as s:
        s.add(PrinterModelRecord(id="new", plugin_id="mock", manufacturer_id="m", model_id="one", display_name="One"))
        await s.flush()
        s.add(FileMachineEligibility(file_id=file, model_uuid="new"))
        (await s.get(UploadedFile, file)).eligibility_known = True
        await s.commit()
    await _make_lost(client, lib, "A/a.gcode")
    assert (await _repair(client, lost, file)).json()["eligibility"] == {"known": True, "model_uuids": ["new"]}


@pytest.mark.parametrize("content, kept", [(b"G28\n", "old"), (b"G29\n", "new")])
async def test_a_repaired_sliced_file_is_the_version_its_bytes_are(client, lib, session_factory, content, kept):
    model = await _upload(client, "foot.stl", b"foot")
    lost, file = await _upload(client, "a.gcode", b"G28\n"), await _upload(client, "b.gcode", content, "/B")
    async with session_factory() as s:
        old, new = _version(lost, model, cache_key="old"), _version(file, model, cache_key="new")
        s.add_all([old, new])
        await s.flush()
        s.add(_job(model, "complete", sliced_version_id=new.id))
        await s.commit()
    await _make_lost(client, lib, "A/a.gcode")
    async with session_factory() as s:
        (await s.get(UploadedFile, lost)).pack_recipe_hash, (await s.get(UploadedFile, file)).pack_recipe_hash = "old", "new"
        await s.commit()
    assert (await _repair(client, lost, file)).status_code == 200
    async with session_factory() as s:
        assert (await s.get(UploadedFile, lost)).pack_recipe_hash == kept                      # which recipe these bytes were packed by
        (version,) = (await s.execute(select(SlicedVersion))).scalars()
        assert (version.file_id, version.source_file_id, version.cache_key) == (lost, model, kept)
        assert (await s.execute(select(Job.sliced_version_id))).scalar_one() == version.id     # the job still knows its slice


async def test_a_repaired_sliced_file_with_other_bytes_is_no_longer_that_models_version(client, lib, session_factory):
    model = await _upload(client, "foot.stl", b"foot")
    lost, file = await _upload(client, "a.gcode", b"G28\n"), await _upload(client, "b.gcode", b"G29\n", "/B")
    async with session_factory() as s:
        s.add(_version(lost, model))
        await s.commit()
    await _make_lost(client, lib, "A/a.gcode")
    assert (await _repair(client, lost, file)).json()["sliced_version"]["source_file_id"] is None


async def test_a_repair_that_would_lose_something_or_makes_no_sense_changes_nothing(client, lib, session_factory):
    lost, file, other = await _upload(client, "foot.stl", b"foot"), await _upload(client, "b.stl", b"b"), await _upload(client, "c.stl", b"c")
    kit, away = await _upload(client, "kit.3mf", b"kit"), await _upload(client, "away.stl", b"away")
    async with session_factory() as s:
        history = UploadedFile(original_filename="h.stl", relative_path="job-history:/packs/1/h.stl", folder="/", plates=[], uploaded_at="t")
        parts = [Part(name=n, name_key=n.lower(), created_at="t", updated_at="t") for n in ("Foot", "Base")]
        s.add_all([history, _job(other, "printing"), *parts])
        await s.flush()
        s.add_all([PartFile(part_id=p.id, file_id=f, created_at="t") for p, f in zip(parts, (lost, file))])
        await s.commit()
        history_id = history.id
    await _make_lost(client, lib, "A/foot.stl", "A/away.stl")
    (lib / "A" / "away.stl").write_bytes(b"not that one")
    before = await _files(client)

    refused = {}
    for entry, target in ((lost, file), (lost, other), (lost, kit), (lost, away), (lost, lost), (lost, history_id), (lost, 999), (999, file), (file, other)):
        r = await _repair(client, entry, target)
        refused[(entry, target)] = (r.status_code, r.json()["detail"])

    assert refused == {
        (lost, file): (409, "b.stl is the part “Base”, and this lost file the part “Foot”. Unlink one of them first"),
        (lost, other): (409, "Job #1 is using c.stl right now. Try again when it is done"),
        (lost, kit): (422, "kit.3mf is another kind of file than foot.stl"),
        (lost, away): (409, "away.stl is not on the disk"),
        (lost, lost): (422, "Choose another file of the library"), (lost, history_id): (422, "Choose another file of the library"),
        (lost, 999): (404, "File 999 not found"), (999, file): (404, "File 999 not found"),
        (file, other): (409, "b.stl is not lost"),
    }
    assert await _files(client) == before


async def test_a_job_that_starts_while_a_file_is_read_stops_the_repair(client, lib, session_factory, monkeypatch):
    lost, file = await _upload(client, "foot.stl", b"foot"), await _upload(client, "b.stl", b"b")
    await _make_lost(client, lib, "A/foot.stl")
    refuse, asked = lost_files._refuse, []

    async def then_a_job_starts(*a):
        await refuse(*a)
        if not asked:
            async with session_factory() as s:
                s.add(_job(file, "slicing"))
                await s.commit()
        asked.append(1)
    monkeypatch.setattr(lost_files, "_refuse", then_a_job_starts)

    assert (await _repair(client, lost, file)).status_code == 409
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {lost: True, file: False}


async def test_a_repaired_gcode_keeps_its_model_when_only_the_other_entry_knew_it(client, lib, session_factory):
    model = await _upload(client, "foot.stl", b"foot")
    lost, file = await _upload(client, "a.gcode", b"G28\n"), await _upload(client, "b.gcode", b"G28\n", "/B")
    async with session_factory() as s:
        old, new = _version(lost, None, cache_key="old"), _version(file, model, cache_key="new")
        s.add_all([old, new])
        await s.flush()
        s.add_all([_job(model, "complete", sliced_version_id=v.id) for v in (old, new)])
        await s.commit()
    await _make_lost(client, lib, "A/a.gcode")
    assert (await _repair(client, lost, file)).status_code == 200
    async with session_factory() as s:
        (version,) = (await s.execute(select(SlicedVersion))).scalars()
        assert (version.file_id, version.source_file_id, version.cache_key) == (lost, model, "new")
        assert (await s.execute(select(Job.sliced_version_id))).scalars().all() == [version.id] * 2


@pytest.mark.parametrize("same_part, mine, theirs, why", [
    (False, ("file", ""), ("3mf_plate", "1"), "b.3mf is the part “Base”, and this lost file the part “Foot”. Unlink one of them first"),
    (True, ("file", ""), ("3mf_plate", "1"),
     "b.3mf and this lost file are both linked to the part “Foot”, but not to the same pieces of it. Unlink one of them first"),
    (False, ("3mf_plate", "1"), ("3mf_plate", "2"), None),                                     # two plates can be two parts
    (True, ("3mf_plate", "1"), ("3mf_plate", "2"), None)])
async def test_a_repair_keeps_what_part_each_piece_is(client, lib, session_factory, same_part, mine, theirs, why):
    lost, file = await _upload(client, "a.3mf", b"a"), await _upload(client, "b.3mf", b"b")
    async with session_factory() as s:
        parts = [Part(name=n, name_key=n.lower(), created_at="t", updated_at="t") for n in ("Foot", "Base")]
        s.add_all(parts)
        await s.flush()
        s.add_all([PartFile(part_id=parts[0].id, file_id=lost, target_kind=mine[0], target_ref=mine[1], created_at="t"),
                   PartFile(part_id=parts[0 if same_part else 1].id, file_id=file, target_kind=theirs[0], target_ref=theirs[1], created_at="t")])
        await s.commit()
    await _make_lost(client, lib, "A/a.3mf")
    r = await _repair(client, lost, file)
    assert (r.status_code, r.json().get("detail")) == ((409, why) if why else (200, None))
    async with session_factory() as s:
        links = (await s.execute(select(PartFile.file_id, PartFile.target_ref).order_by(PartFile.id))).all()
    assert links == [(lost, mine[1]), (file if why else lost, theirs[1])]


async def test_a_lost_file_that_is_back_is_not_repaired(client, lib):
    lost, file = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b")
    await _make_lost(client, lib, "A/a.stl")
    (lib / "A" / "a.stl").write_bytes(b"a")
    r = await _repair(client, lost, file)
    assert (r.status_code, r.json()["detail"]) == (409, "a.stl is back on the disk, so it is not lost any more")
    assert {i: (f["relative_path"], f["missing"]) for i, f in (await _files(client)).items()} == {lost: ("A/a.stl", False), file: ("A/b.stl", False)}


def _during_the_read(monkeypatch, what) -> None:
    """Let `what` happen while a repair reads the file."""
    loop, parse, once = asyncio.get_running_loop(), LibraryScanner.parse_plates, []

    def reading(self, *a):
        plates = parse(self, *a)
        if not once:
            once.append(1)
            asyncio.run_coroutine_threadsafe(what(), loop).result(10)
        return plates
    monkeypatch.setattr(LibraryScanner, "parse_plates", reading)


CHANGED = "b.stl or the lost entry was just changed by someone else. Reload and try again"


async def test_of_two_repairs_with_one_file_the_first_gets_it(client, lib, session_factory, monkeypatch):
    first, second, file = [await _upload(client, n, n.encode()) for n in ("a.stl", "c.stl", "b.stl")]
    await _make_lost(client, lib, "A/a.stl", "A/c.stl")
    _during_the_read(monkeypatch, lambda: _repair(client, first, file))
    r = await _repair(client, second, file)
    assert (r.status_code, r.json()["detail"]) == (409, CHANGED)
    assert {i: f["missing"] for i, f in (await _files(client)).items()} == {first: False, second: True}


@pytest.mark.parametrize("content", [b"a.stl", b"other"])                                    # what the lost file held, or not
async def test_an_entry_is_repaired_once(client, lib, monkeypatch, content):
    lost, file, other = await _upload(client, "a.stl", b"a.stl"), await _upload(client, "b.stl", b"b"), await _upload(client, "c.stl", content, "/C")
    await _make_lost(client, lib, "A/a.stl")
    _during_the_read(monkeypatch, lambda: _repair(client, lost, other))
    r = await _repair(client, lost, file)
    assert (r.status_code, r.json()["detail"]) == (409, CHANGED)
    assert {i: f["relative_path"] for i, f in (await _files(client)).items()} == {lost: "C/c.stl", file: "A/b.stl"}


async def test_a_file_that_is_renamed_during_a_repair_stays_an_entry_of_its_own(client, lib, monkeypatch):
    lost, file = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b")
    await _make_lost(client, lib, "A/a.stl")
    _during_the_read(monkeypatch, lambda: client.patch(f"/api/v1/files/{file}", json={"name": "z.stl"}))
    assert (await _repair(client, lost, file)).status_code == 409
    assert {i: (f["relative_path"], f["missing"]) for i, f in (await _files(client)).items()} == {lost: ("A/a.stl", True), file: ("A/z.stl", False)}


async def test_a_file_that_goes_during_a_repair_leaves_the_entry_lost(client, lib, monkeypatch):
    lost, file = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b")
    await _make_lost(client, lib, "A/a.stl")

    async def it_goes():
        (lib / "A" / "b.stl").unlink()
    _during_the_read(monkeypatch, it_goes)
    assert (await _repair(client, lost, file)).status_code == 409
    assert (await _files(client))[lost]["relative_path"] == "A/a.stl"


async def test_a_file_that_is_being_deleted_is_not_taken(client, lib, session_factory, monkeypatch):
    """Deleting flags the row of a printed file first and takes the file after that: in between it looks as if it were there."""
    lost, file = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b")
    async with session_factory() as s:
        s.add(_job(file, "complete"))
        await s.commit()
    await _make_lost(client, lib, "A/a.stl")
    repaired, flagged, loop = asyncio.Event(), asyncio.Event(), asyncio.get_running_loop()
    delete, deleting = LocalDiskArtifactStore.delete, []

    def slow(self, key, **kw):
        if key == "A/b.stl":
            loop.call_soon_threadsafe(flagged.set)
            asyncio.run_coroutine_threadsafe(repaired.wait(), loop).result(10)
        return delete(self, key, **kw)
    monkeypatch.setattr(LocalDiskArtifactStore, "delete", slow)

    async def someone_deletes():
        deleting.append(asyncio.create_task(client.delete(f"/api/v1/files/{file}")))
        await flagged.wait()
    _during_the_read(monkeypatch, someone_deletes)
    r = await _repair(client, lost, file)
    repaired.set()
    assert (await deleting[0]).status_code == 200
    assert (r.status_code, r.json()["detail"]) == (409, CHANGED)
    f = (await _files(client))[lost]
    assert (f["relative_path"], f["missing"]) == ("A/a.stl", True)


async def test_a_file_that_goes_before_it_is_read_is_a_409(client, lib, monkeypatch):
    lost, file = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b")
    await _make_lost(client, lib, "A/a.stl")
    refuse = lost_files._refuse

    async def and_it_goes(*a):
        await refuse(*a)
        (lib / "A" / "b.stl").unlink(missing_ok=True)
    monkeypatch.setattr(lost_files, "_refuse", and_it_goes)
    r = await _repair(client, lost, file)
    assert (r.status_code, r.json()["detail"]) == (409, "b.stl can't be read")


async def test_something_new_that_points_at_the_file_stops_the_repair(client, lib, monkeypatch):
    lost, file = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b")
    await _make_lost(client, lib, "A/a.stl")

    async def fails(*_a):
        raise IntegrityError("x", {}, Exception("FOREIGN KEY constraint failed"))
    monkeypatch.setattr(lost_files, "_hand_over_facts", fails)
    r = await _repair(client, lost, file)
    assert (r.status_code, r.json()["detail"]) == (409, "b.stl was just changed by someone else. Reload and try again")


@pytest.mark.parametrize("status", ["sliced", "printing"])
@pytest.mark.parametrize("content, code", [(b"a", 200), (b"other", 409)])
async def test_a_job_that_was_sliced_from_the_lost_file_keeps_it_until_it_is_done(client, lib, session_factory, status, content, code):
    """Its G-code is ready (a slicer warning can hold it for days): the job must not end up as a print of other content."""
    lost, file = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", content, "/B")
    async with session_factory() as s:
        s.add(_job(lost, status))
        await s.commit()
    await _make_lost(client, lib, "A/a.stl")
    r = await _repair(client, lost, file)
    assert r.status_code == code
    if code == 409:
        assert r.json()["detail"].startswith("Job #1 was sliced from the lost file and is not done, and b.stl has other content.")
        assert (await _files(client))[lost]["missing"] is True


async def test_the_file_of_a_sliced_job_is_not_deleted(client, lib, session_factory):
    fid = await _upload(client, "a.stl", b"a")
    async with session_factory() as s:
        s.add(_job(fid, "sliced"))
        await s.commit()
    assert (await client.delete(f"/api/v1/files/{fid}")).status_code == 409
    assert (lib / "A" / "a.stl").exists() and fid in await _files(client)


async def test_a_repair_wakes_the_queue(client, lib, monkeypatch):
    lost, file = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b")
    await _make_lost(client, lib, "A/a.stl")
    woken = []
    monkeypatch.setattr(files_route.queue_engine, "wake", lambda: woken.append(1))
    await _repair(client, lost, file)
    assert woken == [1]


async def _with_preview(client, lib, monkeypatch) -> tuple[int, int]:
    """Two files whose plates have a preview, the first one lost."""
    def parse(abs_path, thumb_dir):
        (thumb_dir / "plate_1.png").write_bytes(abs_path.read_bytes())
        return [PlateInfo(plate_number=1, thumbnail_path=str(thumb_dir / "plate_1.png"), estimated_time=0, filament_g=0)]
    monkeypatch.setattr(LibraryScanner, "_parse_local", staticmethod(parse))
    ids = await _upload(client, "a.stl", b"a"), await _upload(client, "b.stl", b"b")
    await _make_lost(client, lib, "A/a.stl")
    return ids


async def test_a_repaired_entry_shows_the_previews_of_its_new_file(client, lib, tmp_path, monkeypatch):
    lost, file = await _with_preview(client, lib, monkeypatch)
    f = (await _repair(client, lost, file)).json()
    assert (await client.get(f["thumbnail_url"])).content == b"b"
    assert len(list((tmp_path / "filecache").rglob("*.png"))) == 1                             # those of both old entries are gone


async def test_a_refused_repair_leaves_the_previews_of_the_lost_entry(client, lib, tmp_path, session_factory, monkeypatch):
    lost, file = await _with_preview(client, lib, monkeypatch)

    async def a_job_starts():
        async with session_factory() as s:
            s.add(_job(file, "printing"))
            await s.commit()
    _during_the_read(monkeypatch, a_job_starts)
    assert (await _repair(client, lost, file)).status_code == 409
    assert (await client.get((await _files(client))[lost]["thumbnail_url"])).content == b"a"
    assert len(list((tmp_path / "filecache").rglob("*.png"))) == 2


async def test_a_repair_leaves_no_thumbnails_of_the_entry_that_went(client, lib, tmp_path):
    lost, file = await _upload(client, "foot.stl", b"foot"), await _upload(client, "b.stl", b"b")
    thumbs = tmp_path / "filecache" / str(file) / "thumbnails"
    thumbs.mkdir(parents=True)
    (thumbs / "plate_1.png").write_bytes(b"png")
    await _make_lost(client, lib, "A/foot.stl")
    await _repair(client, lost, file)
    assert not (thumbs / "plate_1.png").exists()
