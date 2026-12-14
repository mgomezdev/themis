"""Links from a pre-sliced library file to the models it prints (BIZ-392)."""
import io

import pytest

from app import config
from app.models import Job

GCODE = (b"; HEADER\nEXCLUDE_OBJECT_DEFINE NAME=Benchy_Hull.stl_id_0_copy_0 CENTER=10,10 POLYGON=[[0,0],[20,0],[20,20],[0,20]]\n"
         b"EXCLUDE_OBJECT_DEFINE NAME=Cube_id_1_copy_0 CENTER=50,50 POLYGON=[[40,40],[60,40],[60,60],[40,60]]\n"
         b"G1 X10 Y10 E1\n")


@pytest.fixture
def lib(tmp_path, monkeypatch):
    library = tmp_path / "library"; library.mkdir()
    cache = tmp_path / "filecache"; cache.mkdir()
    monkeypatch.setattr(config, "get_library_dir", lambda: library)
    monkeypatch.setattr(config, "get_filecache_dir", lambda: cache)
    return library


async def _upload(client, name: str, content: bytes) -> int:
    r = await client.post("/api/v1/files/upload", files={"file": (name, io.BytesIO(content), "application/octet-stream")})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _complete_jobs(factory, file_id: int, n: int):
    async with factory() as s:
        for _ in range(n):
            s.add(Job(uploaded_file_id=file_id, plate_number=1, status="complete", created_at="t", updated_at="t"))
        s.add(Job(uploaded_file_id=file_id, plate_number=1, status="failed", created_at="t", updated_at="t"))   # not counted
        await s.commit()


async def test_a_gcode_links_to_the_models_it_prints_and_their_prints_count_for_the_model(client, lib, session_factory):
    gcode = await _upload(client, "history_plate.gcode", GCODE)
    hull = await _upload(client, "Benchy Hull.stl", b"solid hull\nendsolid\n")
    cube = await _upload(client, "Cube.stl", b"solid cube\nendsolid\n")
    await _complete_jobs(session_factory, gcode, 2)
    await _complete_jobs(session_factory, hull, 1)

    put = await client.put(f"/api/v1/files/{gcode}/links", json={"model_file_ids": [cube, hull]})

    assert put.status_code == 200, put.text
    assert [(p["file_id"], p["filename"]) for p in put.json()["prints"]] == [(hull, "Benchy Hull.stl"), (cube, "Cube.stl")]
    assert put.json()["completed_jobs"] == 2
    model = (await client.get(f"/api/v1/files/{hull}/links")).json()
    assert model["printed_by"] == [{"file_id": gcode, "filename": "history_plate.gcode", "completed_jobs": 2}]
    assert model["completed_jobs"] == 3                                      # its own job plus the linked G-code's

    again = await client.put(f"/api/v1/files/{gcode}/links", json={"model_file_ids": [cube]})          # replaces the set

    assert [p["file_id"] for p in again.json()["prints"]] == [cube]
    assert (await client.get(f"/api/v1/files/{hull}/links")).json() == {"prints": [], "printed_by": [], "completed_jobs": 1}


async def test_deleting_a_model_drops_its_link(client, lib):
    gcode = await _upload(client, "plate.gcode", GCODE)
    cube = await _upload(client, "Cube.stl", b"solid cube\nendsolid\n")
    await client.put(f"/api/v1/files/{gcode}/links", json={"model_file_ids": [cube]})

    assert (await client.delete(f"/api/v1/files/{cube}")).status_code == 200

    assert (await client.get(f"/api/v1/files/{gcode}/links")).json()["prints"] == []


@pytest.mark.parametrize("case", ["from_model", "to_gcode", "unknown"])
async def test_only_a_presliced_file_links_and_only_to_library_models(client, lib, case):
    gcode = await _upload(client, "plate.gcode", GCODE)
    other = await _upload(client, "other.gcode", GCODE + b"; other\n")
    cube = await _upload(client, "Cube.stl", b"solid cube\nendsolid\n")
    src, ids = {"from_model": (cube, [cube]), "to_gcode": (gcode, [other]), "unknown": (gcode, [cube, 99999])}[case]

    r = await client.put(f"/api/v1/files/{src}/links", json={"model_file_ids": ids})

    assert r.status_code == 422
    assert (await client.get(f"/api/v1/files/{gcode}/links")).json()["prints"] == []


async def test_suggestions_come_from_plate_object_labels_and_the_file_name(client, lib):
    gcode = await _upload(client, "Gear_PLA_0.2mm.gcode", GCODE)
    hull = await _upload(client, "Benchy_Hull.stl", b"solid hull\nendsolid\n")
    benchy = await _upload(client, "Benchy.stl", b"solid benchy\nendsolid\n")     # "Benchy Hull" fits the label better: first
    await _upload(client, "Hull.stl", b"solid h\nendsolid\n")                    # a later word of the label: not a match
    cube = await _upload(client, "Cube.3mf", b"PK-not-really")
    gear = await _upload(client, "Gear.stl", b"solid gear\nendsolid\n")
    await _upload(client, "Unrelated.stl", b"solid u\nendsolid\n")
    await client.put(f"/api/v1/files/{gcode}/links", json={"model_file_ids": [cube]})            # already linked: not offered

    out = (await client.get(f"/api/v1/files/{gcode}/link-suggestions")).json()

    assert [(s["file_id"], s["reason"]) for s in out] == [(hull, "object"), (benchy, "object"), (gear, "filename")]
    assert (await client.get(f"/api/v1/files/{hull}/link-suggestions")).json() == []


def _gcode_3mf(*plates: bytes) -> bytes:
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, body in enumerate(plates, start=1):
            z.writestr(f"Metadata/plate_{n}.gcode", body)
    return buf.getvalue()


async def test_suggestions_read_every_plate_of_a_sliced_archive(client, lib, session_factory):
    from app.models import UploadedFile
    archive = await _upload(client, "batch.gcode.3mf", _gcode_3mf(
        b"EXCLUDE_OBJECT_DEFINE NAME=Gear_id_0_copy_0 CENTER=1,1 POLYGON=[[0,0],[2,0],[2,2],[0,2]]\n",
        b"EXCLUDE_OBJECT_DEFINE NAME=Knob_id_0_copy_0 CENTER=1,1 POLYGON=[[0,0],[2,0],[2,2],[0,2]]\n"))
    async with session_factory() as s:                     # two plates, whatever the upload's own plate scan found
        (await s.get(UploadedFile, archive)).plates = [{"plate_number": 1}, {"plate_number": 2}]
        await s.commit()
    gear = await _upload(client, "Gear.stl", b"solid gear\nendsolid\n")
    knob = await _upload(client, "Knob.stl", b"solid knob\nendsolid\n")

    out = (await client.get(f"/api/v1/files/{archive}/link-suggestions")).json()

    assert sorted(s["file_id"] for s in out) == sorted([gear, knob])


async def test_models_missing_on_disk_are_not_suggested_and_a_missing_artifact_suggests_by_name(client, lib, session_factory):
    from app.models import UploadedFile
    gcode = await _upload(client, "Gear_v2.gcode", GCODE)
    gear = await _upload(client, "Gear.stl", b"solid gear\nendsolid\n")
    cube = await _upload(client, "Cube.stl", b"solid cube\nendsolid\n")
    hull = await _upload(client, "Benchy_Hull.stl", b"solid hull\nendsolid\n")
    async with session_factory() as s:
        (await s.get(UploadedFile, hull)).missing = True
        await s.commit()
    before = [(s["file_id"], s["reason"]) for s in (await client.get(f"/api/v1/files/{gcode}/link-suggestions")).json()]
    assert before == [(cube, "object"), (gear, "filename")]                  # Benchy_Hull is on the plate but missing

    gone = list(lib.rglob("Gear_v2.gcode"))
    for p in gone:
        p.unlink()                                          # the G-code itself gone from disk: no labels, name still works
    assert gone
    out = (await client.get(f"/api/v1/files/{gcode}/link-suggestions")).json()

    assert [(s["file_id"], s["reason"]) for s in out] == [(gear, "filename")]


@pytest.mark.parametrize("method,path", [("GET", "links"), ("PUT", "links"), ("GET", "link-suggestions")])
async def test_an_unknown_file_is_404(client, lib, method, path):
    r = await client.request(method, f"/api/v1/files/99999/{path}", json={"model_file_ids": []} if method == "PUT" else None)
    assert r.status_code == 404
