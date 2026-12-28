"""Part names on library files: what a file makes, in the person's words (`services/file_parts.py`)."""
import io
from unittest.mock import patch

import pytest

from app import config
from tests.project_files import _two_plate_3mf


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


async def _put(client, file_id: int, *parts):
    return await client.put(f"/api/v1/files/{file_id}/parts", json={"parts": list(parts)})


def _names_objects(objects: list[tuple[str, str]]):
    from app.services.providers.contract import ModelObject
    from tests.fake_providers import FakeProjectConstructor
    packer = FakeProjectConstructor()
    packer.list_objects = lambda path: [ModelObject(i, n, 1) for i, n in objects]
    return patch("app.services.providers.construction.get_project_constructor", return_value=packer)


async def test_an_stl_is_one_named_part_and_the_library_shows_it(client, lib):
    cube = await _upload(client, "v3_final.stl", b"solid cube\nendsolid\n")
    other = await _upload(client, "other.stl", b"solid other\nendsolid\n")
    assert (await client.get(f"/api/v1/files/{cube}/parts")).json() == []

    r = await _put(client, cube, {"name": "  Left   bracket "})

    assert r.status_code == 200, r.text
    part_id = r.json()[0]["part_id"]
    assert r.json() == [{"part_id": part_id, "target_kind": "file", "target_ref": None, "target_label": None, "name": "Left bracket"}]
    assert (await client.get(f"/api/v1/parts/{part_id}")).json()["name"] == "Left bracket"
    assert (await client.get(f"/api/v1/files/{cube}/parts")).json() == r.json()
    listed = {f["id"]: f["part_names"] for f in (await client.get("/api/v1/files")).json()}
    assert listed == {cube: ["Left bracket"], other: []}

    assert (await _put(client, cube)).json() == []                       # an empty set clears it
    assert (await client.get(f"/api/v1/files/{cube}/parts")).json() == []


async def test_a_3mf_names_several_parts_and_objects_sharing_a_name_are_one_part(client, lib):
    kit = await _upload(client, "kit.3mf", _two_plate_3mf())
    with _names_objects([("8", "lid_a"), ("9", "lid_b"), ("10", "base")]):
        r = await _put(client, kit, {"name": "Base", "target_kind": "3mf_object", "target_ref": "10"},
                       {"name": "Lid", "target_kind": "3mf_object", "target_ref": "8"},
                       {"name": "lid", "target_kind": "3mf_object", "target_ref": "9"},
                       {"name": "Spare", "target_kind": "3mf_plate", "target_ref": "2"})

    assert r.status_code == 200, r.text
    assert [(p["target_label"], p["name"]) for p in r.json()] == [("Plate 2", "Spare"), ("lid_a", "Lid"), ("lid_b", "Lid"), ("base", "Base")]
    assert (await client.get("/api/v1/files")).json()[0]["part_names"] == ["Spare", "Lid", "Base"]


async def test_a_name_used_on_another_file_keeps_its_spelling_and_names_are_offered_once(client, lib):
    a = await _upload(client, "a.stl", b"solid a\nendsolid\n")
    b = await _upload(client, "b.stl", b"solid b\nendsolid\n")
    c = await _upload(client, "c.stl", b"solid c\nendsolid\n")
    await _put(client, a, {"name": "Left Bracket"})
    assert (await _put(client, b, {"name": "left bracket"})).json()[0]["name"] == "Left Bracket"
    await _put(client, c, {"name": "axle"})

    assert (await client.get("/api/v1/files/part-names")).json() == ["axle", "Left Bracket"]

    # both files are now files of the one part
    [part] = (await client.get("/api/v1/parts", params={"search": "left"})).json()
    assert [f["file_id"] for f in part["files"]] == [a, b]


async def test_taking_a_name_off_leaves_the_part_in_the_library(client, lib):
    cube = await _upload(client, "Cube.stl", b"solid cube\nendsolid\n")
    part_id = (await _put(client, cube, {"name": "Cube"})).json()[0]["part_id"]
    await client.patch(f"/api/v1/parts/{part_id}", json={"default_file_id": cube})
    await _put(client, cube)
    part = (await client.get(f"/api/v1/parts/{part_id}")).json()
    assert (part["files"], part["default_file_id"]) == ([], None)


@pytest.mark.parametrize("kind, said", [("purchased", "a purchased part"), ("assembly", "an assembly")])
async def test_a_file_cannot_be_named_after_a_part_that_is_not_printed(client, lib, kind, said):
    cube = await _upload(client, "Cube.stl", b"solid cube\nendsolid\n")
    await client.post("/api/v1/parts", json={"name": "M3 screw", "kind": kind})
    r = await _put(client, cube, {"name": "m3 SCREW"})
    assert r.status_code == 422 and said in r.json()["detail"], r.text
    assert (await client.get(f"/api/v1/files/{cube}/parts")).json() == []
    assert "M3 screw" not in (await client.get("/api/v1/files/part-names")).json()


async def test_search_finds_a_file_by_its_part_name(client, lib):
    cube = await _upload(client, "v3_final.stl", b"solid cube\nendsolid\n")
    await _upload(client, "other.stl", b"solid other\nendsolid\n")
    await _put(client, cube, {"name": "Left bracket"})
    assert [f["id"] for f in (await client.get("/api/v1/files", params={"search": "BRACKET"})).json()] == [cube]


@pytest.mark.parametrize("parts, detail", [
    ([{"name": "   "}], "A part needs a name"),
    ([{"name": "A", "target_kind": "3mf_plate", "target_ref": "3"}], "has no plate 3"),
    ([{"name": "A", "target_kind": "3mf_object", "target_ref": "77"}], "has no object 77"),
    ([{"name": "A", "target_kind": "3mf_object"}], "Name the object"),
    ([{"name": "A", "target_kind": "3mf_plate", "target_ref": "1"}, {"name": "B", "target_kind": "3mf_plate", "target_ref": "01"}],
     "Plate 1 is named twice"),
])
async def test_a_bad_part_is_refused_and_the_saved_names_stay(client, lib, parts, detail):
    kit = await _upload(client, "kit.3mf", _two_plate_3mf())
    before = (await _put(client, kit, {"name": "Kit"})).json()
    with _names_objects([("8", "lid")]):
        r = await _put(client, kit, *parts)
    assert r.status_code == 422 and detail in r.json()["detail"], r.text
    assert (await client.get(f"/api/v1/files/{kit}/parts")).json() == before


async def test_an_stl_has_no_plates_to_name(client, lib):
    cube = await _upload(client, "Cube.stl", b"solid cube\nendsolid\n")
    r = await _put(client, cube, {"name": "A", "target_kind": "3mf_plate", "target_ref": "1"})
    assert r.status_code == 422 and "only a 3MF has plates and objects" in r.json()["detail"]


async def test_deleting_the_file_unlinks_it_and_keeps_the_part(client, lib):
    cube = await _upload(client, "Cube.stl", b"solid cube\nendsolid\n")
    part_id = (await _put(client, cube, {"name": "Cube"})).json()[0]["part_id"]
    await client.patch(f"/api/v1/parts/{part_id}", json={"default_file_id": cube})
    assert (await client.delete(f"/api/v1/files/{cube}")).status_code == 200
    part = (await client.get(f"/api/v1/parts/{part_id}")).json()
    assert (part["name"], part["files"], part["default_file_id"]) == ("Cube", [], None)


@pytest.mark.parametrize("method", ["GET", "PUT"])
async def test_an_unknown_file_is_404(client, lib, method):
    r = await client.request(method, "/api/v1/files/99999/parts", json={"parts": []} if method == "PUT" else None)
    assert r.status_code == 404


async def test_a_project_keeps_its_stls_as_library_parts(client, lib):
    bin_a = await _upload(client, "bin_1x1.stl", b"solid a\nendsolid\n")
    named = await _upload(client, "v3_final.stl", b"solid b\nendsolid\n")
    twin = await _upload(client, "Bin_1x1.stl", b"solid c\nendsolid\n")       # same name, another file
    kit = await _upload(client, "kit.3mf", _two_plate_3mf())
    await _put(client, named, {"name": "Divider"})
    project = (await client.post("/api/v1/projects", json={"name": "Screw drawer"})).json()["id"]
    items = f"/api/v1/projects/{project}/items"
    for file_id, quantity in ((bin_a, 4), (bin_a, 2), (named, 1), (twin, 3), (kit, 1)):
        assert (await client.post(items, json={"file_id": file_id, "quantity": quantity})).status_code == 201

    r = await client.post(f"{items}/save-parts")

    assert r.status_code == 200, r.text
    assert r.json() == {"saved": 3}
    rows = (await client.get(items)).json()
    assert [(i["file_id"], i["quantity"], i["part_name"]) for i in rows] == [
        (bin_a, 4, "bin_1x1"), (bin_a, 2, "bin_1x1"), (named, 1, "Divider"), (twin, 3, "Bin_1x1 (2)"), (kit, 1, None)]
    assert (await client.get(f"/api/v1/files/{bin_a}/parts")).json()[0]["part_id"] == rows[0]["library_part_id"]
    assert [p["name"] for p in (await client.get("/api/v1/parts")).json()] == ["bin_1x1", "Bin_1x1 (2)", "Divider"]

    assert (await client.post(f"{items}/save-parts")).json() == {"saved": 0}      # nothing is made twice
    assert len((await client.get("/api/v1/parts")).json()) == 3
    assert (await client.post("/api/v1/projects/999/items/save-parts")).status_code == 404
