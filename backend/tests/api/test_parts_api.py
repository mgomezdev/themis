"""The part library (`/api/v1/parts`): parts with or without files, assemblies, defaults, and what each brings into a project."""
import asyncio
import io
import random
from collections import Counter
from unittest.mock import patch

import pytest
from sqlalchemy import text

from app import config
from app.services import part_library
from tests.project_files import _two_plate_3mf

API = "/api/v1/parts"


@pytest.fixture(autouse=True)
def lib(tmp_path, monkeypatch):
    library = tmp_path / "library"; library.mkdir()
    cache = tmp_path / "filecache"; cache.mkdir()
    monkeypatch.setattr(config, "get_library_dir", lambda: library)
    monkeypatch.setattr(config, "get_filecache_dir", lambda: cache)
    return library


async def _upload(client, name: str, content: bytes | None = None) -> int:
    r = await client.post("/api/v1/files/upload",
                          files={"file": (name, io.BytesIO(content or f"solid {name}\nendsolid\n".encode()), "application/octet-stream")})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _part(client, name: str, kind: str = "printed", *, files=(), of=(), **fields) -> int:
    r = await client.post(API, json={"name": name, "kind": kind, **fields})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    if files:
        assert (await _files(client, pid, *files)).status_code == 200
    if of:
        r = await _components(client, pid, *of)
        assert r.status_code == 200, r.text
    return pid


async def _files(client, pid: int, *files):
    return await client.put(f"{API}/{pid}/files", json={"files": [f if isinstance(f, dict) else {"file_id": f} for f in files]})


async def _components(client, pid: int, *of):
    return await client.put(f"{API}/{pid}/components", json={"components": [{"part_id": p, "quantity": q} for p, q in of]})


async def _get(client, pid: int) -> dict:
    r = await client.get(f"{API}/{pid}")
    assert r.status_code == 200, r.text
    return r.json()


async def _lines(client, pid: int) -> list[dict]:
    r = await client.get(f"{API}/{pid}/contents")
    assert r.status_code == 200, r.text
    return r.json()["lines"]


# ---------- parts ----------

async def test_a_part_needs_only_a_name(client):
    pid = await _part(client, "  Hinge   pin ")
    part = await _get(client, pid)
    assert (part["name"], part["kind"], part["files"], part["components"], part["used_in"], part["default_file_id"]) == \
        ("Hinge pin", "printed", [], [], [], None)
    [line] = await _lines(client, pid)
    assert (line["part_id"], line["quantity"], line["file_id"], line["files"]) == (pid, 1, None, [])


async def test_a_purchased_part_keeps_how_to_buy_it(client):
    pid = await _part(client, "M3x8 screw", "purchased", part_number="91290A113", supplier="McMaster", url="https://example.com/m3",
                      unit_cost=0.08, notes="  ")
    part = await _get(client, pid)
    assert (part["part_number"], part["supplier"], part["url"], part["unit_cost"], part["notes"]) == \
        ("91290A113", "McMaster", "https://example.com/m3", 0.08, None)
    r = await client.patch(f"{API}/{pid}", json={"unit_cost": None, "supplier": "Bolt Depot"})
    assert (r.json()["unit_cost"], r.json()["supplier"], r.json()["part_number"]) == (None, "Bolt Depot", "91290A113")
    assert await _get(client, pid) == r.json()


async def test_the_list_is_a_to_z_and_filters_by_kind_and_text(client):
    await _part(client, "washer", "purchased", supplier="Bolt Depot")
    await _part(client, "Bracket", part_number="BR-1")
    await _part(client, "Shelf", "assembly")

    async def names(**params):
        return [p["name"] for p in (await client.get(API, params=params)).json()]
    assert await names() == ["Bracket", "Shelf", "washer"]
    assert await names(kind="purchased") == ["washer"]
    assert await names(search="BOLT  depot") == ["washer"]
    assert await names(search="br-1") == ["Bracket"]
    assert await names(search="nothing") == []


@pytest.mark.parametrize("body, status, said", [
    ({"name": "  "}, 422, "needs a name"),
    ({"name": "\u200b"}, 422, "needs a name"),                                      # nothing anyone can see
    ({"name": "BRACKET"}, 409, "already a part named “Bracket”"),
    ({"name": "X", "url": "javascript:alert(1)"}, 422, "http"),
    ({"name": "X", "unit_cost": -1}, 422, "unit_cost"),
    ({"name": "X", "kind": "magic"}, 422, "kind"),
])
async def test_a_bad_part_is_refused(client, body, status, said):
    pid = await _part(client, "Bracket")
    r = await client.post(API, json=body)
    assert r.status_code == status and said in r.text, r.text
    assert [p["id"] for p in (await client.get(API)).json()] == [pid]


async def test_renaming_a_part_renames_it_on_its_files_and_cannot_take_another_name(client):
    f = await _upload(client, "a.stl")
    pid = await _part(client, "Braket", files=[f])
    await _part(client, "Lid")
    assert (await client.patch(f"{API}/{pid}", json={"name": "Bracket"})).status_code == 200
    assert (await client.get("/api/v1/files")).json()[0]["part_names"] == ["Bracket"]
    assert (await client.patch(f"{API}/{pid}", json={"name": "bracket"})).json()["name"] == "bracket"     # its own name, respelt
    assert (await client.patch(f"{API}/{pid}", json={"name": "lid"})).status_code == 409
    assert (await client.patch(f"{API}/{pid}", json={"name": None})).status_code == 422
    assert (await _get(client, pid))["name"] == "bracket"


@pytest.mark.parametrize("method, path, body", [
    ("GET", "", None), ("PATCH", "", {"name": "x"}), ("DELETE", "", None), ("GET", "/contents", None),
    ("PUT", "/files", {"files": []}), ("PUT", "/components", {"components": []})])
async def test_an_unknown_part_is_404(client, method, path, body):
    assert (await client.request(method, f"{API}/999{path}", json=body)).status_code == 404


# ---------- files ----------

async def test_a_part_has_many_files_and_one_default(client):
    a, b, c = [await _upload(client, n) for n in ("v1.stl", "v2.stl", "other.stl")]
    pid = await _part(client, "Bracket", files=[a, b])
    assert (await _lines(client, pid))[0]["file_id"] is None                       # two files and no default: a person picks
    assert [(f["filename"], f["usable"]) for f in (await _lines(client, pid))[0]["files"]] == [("v1.stl", True), ("v2.stl", True)]

    r = await client.patch(f"{API}/{pid}", json={"default_file_id": b})
    assert [(f["file_id"], f["is_default"]) for f in r.json()["files"]] == [(a, False), (b, True)]
    assert (await _lines(client, pid))[0]["file_id"] == b

    assert (await client.patch(f"{API}/{pid}", json={"default_file_id": c})).status_code == 422    # not one of its files
    assert (await _get(client, pid))["default_file_id"] == b
    assert (await client.patch(f"{API}/{pid}", json={"default_file_id": None})).json()["default_file_id"] is None


async def test_the_only_file_is_used_without_a_default(client):
    a = await _upload(client, "v1.stl")
    pid = await _part(client, "Bracket", files=[a])
    [line] = await _lines(client, pid)
    assert line["file_id"] == a
    assert line["files"][0]["items"] == [{"kind": "stl", "source_ref": None, "label": None}]


async def test_unlinking_the_default_clears_it_and_keeps_the_others(client):
    a, b = await _upload(client, "a.stl"), await _upload(client, "b.stl")
    pid = await _part(client, "Bracket", files=[a, b])
    await client.patch(f"{API}/{pid}", json={"default_file_id": a})
    part = (await _files(client, pid, b)).json()
    assert ([f["file_id"] for f in part["files"]], part["default_file_id"]) == ([b], None)
    part = (await _files(client, pid, a, b)).json()                                 # linking it again doesn't bring the default back
    assert part["default_file_id"] is None


async def test_deleting_a_file_leaves_the_part_working(client):
    a, b = await _upload(client, "a.stl"), await _upload(client, "b.stl")
    pid = await _part(client, "Bracket", files=[a, b])
    kit = await _part(client, "Kit", "assembly", of=[(pid, 2)])
    await client.patch(f"{API}/{pid}", json={"default_file_id": a})
    assert (await client.delete(f"/api/v1/files/{a}")).status_code == 200
    assert (await _get(client, pid))["default_file_id"] is None
    assert (await _lines(client, kit))[0]["file_id"] == b                           # the one left
    assert (await client.delete(f"/api/v1/files/{b}")).status_code == 200
    [line] = await _lines(client, kit)
    assert (line["name"], line["quantity"], line["file_id"], line["files"]) == ("Bracket", 2, None, [])


async def test_a_file_gone_from_disk_is_never_chosen(client, lib, session_factory):
    a, b = await _upload(client, "a.stl"), await _upload(client, "b.stl")
    pid = await _part(client, "Bracket", files=[a, b])
    await client.patch(f"{API}/{pid}", json={"default_file_id": a})
    async with session_factory() as s:
        await s.execute(text("UPDATE uploaded_files SET missing = 1 WHERE id = :a"), {"a": a})
        await s.commit()
    [line] = await _lines(client, pid)
    assert line["file_id"] is None                                                  # b may be an old version: a person says so
    assert [(f["file_id"], f["usable"]) for f in line["files"]] == [(a, False), (b, True)]
    assert [f["missing"] for f in (await _get(client, pid))["files"]] == [True, False]
    assert (await _get(client, pid))["default_file_id"] == a                        # it may come back


@pytest.mark.parametrize("flag", ["missing", "damaged"])
async def test_an_only_file_that_cannot_be_used_is_not_chosen(client, session_factory, flag):
    a = await _upload(client, "a.stl")
    pid = await _part(client, "Bracket", files=[a])
    async with session_factory() as s:
        await s.execute(text(f"UPDATE uploaded_files SET {flag} = 1"))
        await s.commit()
    [line] = await _lines(client, pid)
    assert (line["file_id"], [f["usable"] for f in line["files"]]) == (None, [False])


def _names_objects(objects: list[tuple[str, str]]):
    from app.services.providers.contract import ModelObject
    from tests.fake_providers import FakeProjectConstructor
    packer = FakeProjectConstructor()
    packer.list_objects = lambda path: [ModelObject(i, n, 1) for i, n in objects]
    return patch("app.services.providers.construction.get_project_constructor", return_value=packer)


async def test_objects_of_one_3mf_come_in_together_and_a_whole_3mf_is_all_its_plates(client):
    kit = await _upload(client, "kit.3mf", _two_plate_3mf())
    spare = await _upload(client, "spare.3mf", _two_plate_3mf() + b"\n")
    with _names_objects([("8", "lid_a"), ("9", "lid_b"), ("10", "base")]):
        lid = await _part(client, "Lid", files=[{"file_id": kit, "target_kind": "3mf_object", "target_ref": r} for r in ("9", "8")])
        part = await _get(client, lid)
        assert [t["target_label"] for t in part["files"][0]["targets"]] == ["lid_a", "lid_b"]
        taken = await _files(client, await _part(client, "Base"), {"file_id": kit, "target_kind": "3mf_object", "target_ref": "8"})
        unknown = await _files(client, lid, {"file_id": kit, "target_kind": "3mf_object", "target_ref": "77"})
    assert taken.status_code == 409 and "lid_a of kit.3mf is already the part “Lid”" in taken.json()["detail"]
    assert unknown.status_code == 422 and "no object 77" in unknown.json()["detail"]
    [line] = await _lines(client, lid)
    assert line["file_id"] == kit
    assert [(i["kind"], i["source_ref"], i["label"]) for i in line["files"][0]["items"]] == \
        [("3mf_object", "8", "lid_a"), ("3mf_object", "9", "lid_b")]

    [line] = await _lines(client, await _part(client, "Spares", files=[spare]))
    assert [(i["kind"], i["source_ref"]) for i in line["files"][0]["items"]] == [("3mf_plate", "1"), ("3mf_plate", "2")]


async def test_a_sliced_file_comes_in_as_gcode(client):
    g = await _upload(client, "bracket.gcode", b"G28\n")
    [line] = await _lines(client, await _part(client, "Bracket", files=[g]))
    assert [(i["kind"], i["source_ref"]) for i in line["files"][0]["items"]] == [("gcode", "1")]


async def test_only_library_files_and_only_printed_parts(client, session_factory):
    a = await _upload(client, "a.stl")
    pid = await _part(client, "Bracket")
    assert (await _files(client, pid, 999)).status_code == 422
    screw = await _part(client, "Screw", "purchased")
    assert (await _files(client, screw, a)).status_code == 409
    async with session_factory() as s:                                               # a job's own copy is history, not library
        await s.execute(text("UPDATE uploaded_files SET relative_path = 'job-history:/1/a.stl' WHERE id = :a"), {"a": a})
        await s.commit()
    assert (await _files(client, pid, a)).status_code == 422
    assert (await _get(client, pid))["files"] == (await _get(client, screw))["files"] == []


# ---------- assemblies ----------

async def test_choosing_an_assembly_brings_in_all_its_parts_with_totals(client):
    f = await _upload(client, "wheel.stl")
    wheel = await _part(client, "Wheel", files=[f])
    screw = await _part(client, "Screw", "purchased", unit_cost=0.1)
    hub = await _part(client, "Hub", "assembly", of=[(wheel, 1), (screw, 4)])
    frame = await _part(client, "Frame")                                             # nothing uploaded for it
    cart = await _part(client, "Cart", "assembly", of=[(hub, 4), (frame, 1), (screw, 2)])
    assert [(li["name"], li["kind"], li["quantity"], li["file_id"], li["unit_cost"]) for li in await _lines(client, cart)] == [
        ("Wheel", "printed", 4, f, None), ("Screw", "purchased", 18, None, 0.1), ("Frame", "printed", 1, None, None)]
    part = await _get(client, cart)
    assert [(c["name"], c["quantity"]) for c in part["components"]] == [("Hub", 4), ("Frame", 1), ("Screw", 2)]
    assert [a["name"] for a in (await _get(client, screw))["used_in"]] == ["Cart", "Hub"]


async def test_an_empty_assembly_brings_in_nothing(client):
    assert await _lines(client, await _part(client, "Later", "assembly")) == []


async def test_an_assembly_cannot_contain_itself(client):
    a = await _part(client, "A", "assembly")
    b = await _part(client, "B", "assembly", of=[(a, 1)])
    c = await _part(client, "C", "assembly", of=[(b, 1)])
    for inside in (a, b, c):
        r = await _components(client, a, (inside, 1))
        assert r.status_code == 409, r.text
        assert ("can't be part of itself" in r.json()["detail"]) is (inside == a)
    assert "“C” already contains “A”" in r.json()["detail"]
    assert (await _get(client, a))["components"] == []


@pytest.mark.parametrize("of, status", [([(999, 1)], 422), ([("bolt", 1), ("bolt", 2)], 422), ([("bolt", 0)], 422)])
async def test_a_bad_list_is_refused_and_the_old_one_stays(client, of, status):
    bolt = await _part(client, "Bolt", "purchased")
    kit = await _part(client, "Kit", "assembly", of=[(bolt, 3)])
    assert (await _components(client, kit, *[(bolt if p == "bolt" else p, q) for p, q in of])).status_code == status
    assert [c["quantity"] for c in (await _get(client, kit))["components"]] == [3]


@pytest.fixture
def slow_checks(monkeypatch):
    """Lets every other request run between a check and its save, and gives the test's event loop a lock of its own."""
    monkeypatch.setattr(part_library, "write_lock", asyncio.Lock())
    edges = part_library._edges

    async def _edges(session):
        found = await edges(session)
        await asyncio.sleep(0.05)
        return found
    monkeypatch.setattr(part_library, "_edges", _edges)


async def test_two_crossing_saves_cannot_make_a_loop(client, slow_checks):
    a, b = await _part(client, "A", "assembly"), await _part(client, "B", "assembly")
    done = await asyncio.gather(_components(client, a, (b, 1)), _components(client, b, (a, 1)))
    assert sorted(r.status_code for r in done) == [200, 409]
    assert sum([len((await _get(client, p))["components"]) for p in (a, b)]) == 1


async def test_deleting_a_part_while_it_is_being_changed_is_answered(client, slow_checks, monkeypatch):
    kind_now = part_library._kind_now

    async def _slow(session, part):
        kind = await kind_now(session, part)
        await asyncio.sleep(0.05)
        return kind
    monkeypatch.setattr(part_library, "_kind_now", _slow)
    f = await _upload(client, "f.stl")
    for change in (lambda p: _files(client, p, f), lambda p: client.patch(f"{API}/{p}", json={"name": "Renamed"})):
        for first in (True, False):
            part = await _part(client, f"Knob {first}")
            both = [change(part), client.delete(f"{API}/{part}")]
            done = await asyncio.gather(*(both if first else reversed(both)))
            changed, deleted = done if first else reversed(done)
            assert deleted.status_code in (200, 204) and changed.status_code in (200, 404, 409), changed.text
            assert (await client.get(f"{API}/{part}")).status_code == 404


async def test_a_kind_change_and_new_links_at_once_never_both_land(client, slow_checks):
    f = await _upload(client, "f.stl")
    screw = await _part(client, "Screw", "purchased")
    for n in range(12):
        kit, knob = await _part(client, f"Kit {n}", "assembly"), await _part(client, f"Knob {n}")
        await asyncio.gather(_components(client, kit, (screw, 1)), client.patch(f"{API}/{kit}", json={"kind": "printed"}))
        await asyncio.gather(_files(client, knob, f), client.patch(f"{API}/{knob}", json={"kind": "purchased"}))
        kit, knob = await _get(client, kit), await _get(client, knob)
        assert (kit["kind"] == "assembly") == bool(kit["components"]), kit
        assert (knob["kind"] == "printed") == bool(knob["files"]), knob
        await _files(client, knob["id"])


async def test_the_whole_file_and_pieces_of_it_are_not_two_parts(client):
    kit = await _upload(client, "kit.3mf", _two_plate_3mf())
    whole, plate = {"file_id": kit}, {"file_id": kit, "target_kind": "3mf_plate", "target_ref": "1"}
    lid, box = await _part(client, "Lid", files=[plate]), await _part(client, "Box")
    r = await _files(client, box, whole)
    assert (r.status_code, r.json()["detail"]) == (409, "Plate 1 of kit.3mf is already the part “Lid”")
    assert (await _files(client, box, whole, plate)).status_code == 422
    await _files(client, lid); await _files(client, box, whole)
    r = await _files(client, lid, plate)
    assert (r.status_code, r.json()["detail"]) == (409, "kit.3mf is already the part “Box”")
    r = await client.put(f"/api/v1/files/{kit}/parts", json={"parts": [{"name": "Box"}, {"name": "Lid", "target_kind": "3mf_plate", "target_ref": "1"}]})
    assert r.status_code == 422
    assert [p["name"] for p in (await client.get(f"/api/v1/files/{kit}/parts")).json()] == ["Box"]


async def test_one_part_is_not_a_plate_and_an_object_of_the_same_file(client):
    kit = await _upload(client, "kit.3mf", _two_plate_3mf())
    plate, lid = {"target_kind": "3mf_plate", "target_ref": "1"}, {"target_kind": "3mf_object", "target_ref": "8"}
    box = await _part(client, "Box")
    with _names_objects([("8", "lid")]):
        r = await _files(client, box, {"file_id": kit, **plate}, {"file_id": kit, **lid})
        assert (r.status_code, r.json()["detail"]) == (422, "Choose the whole of kit.3mf, plates of it or objects in it, not a mix")
        r = await client.put(f"/api/v1/files/{kit}/parts", json={"parts": [{"name": "Box", **plate}, {"name": "box ", **lid}]})
        assert r.status_code == 422 and "could print twice" in r.json()["detail"]
        assert (await _get(client, box))["files"] == []
        r = await client.put(f"/api/v1/files/{kit}/parts", json={"parts": [{"name": "Box", **plate}, {"name": "Lid", **lid}]})
        assert r.status_code == 200                                                        # two parts may be


async def test_kind_cannot_change_under_links(client):
    f = await _upload(client, "a.stl")
    lid = await _part(client, "Lid", files=[f])
    kit = await _part(client, "Kit", "assembly", of=[(lid, 1)])
    assert (await client.patch(f"{API}/{lid}", json={"kind": "purchased"})).status_code == 409
    assert (await client.patch(f"{API}/{kit}", json={"kind": "printed"})).status_code == 409
    assert (await _components(client, lid, (kit, 1))).status_code == 409
    assert [(await _get(client, p))["kind"] for p in (lid, kit)] == ["printed", "assembly"]
    await _files(client, lid)
    assert (await client.patch(f"{API}/{lid}", json={"kind": "purchased"})).json()["kind"] == "purchased"


async def test_a_part_in_use_is_not_deleted_and_an_assembly_leaves_its_parts(client):
    f = await _upload(client, "a.stl")
    lid = await _part(client, "Lid", files=[f])
    kit = await _part(client, "Kit", "assembly", of=[(lid, 1)])
    r = await client.delete(f"{API}/{lid}")
    assert r.status_code == 409 and "“Kit”" in r.json()["detail"]
    assert (await client.delete(f"{API}/{kit}")).json() == {"deleted": kit}
    assert (await _get(client, lid))["used_in"] == []
    assert (await client.delete(f"{API}/{lid}")).status_code == 200
    assert (await client.get(API)).json() == []
    assert [(x["id"], x["part_names"]) for x in (await client.get("/api/v1/files")).json()] == [(f, [])]     # the file stays


# ---------- properties ----------

def _by_routes(edges: dict[int, list[tuple[int, int]]], node: int) -> Counter:
    """The definition, the slow way: walk every route."""
    total: Counter = Counter()
    for child, qty in edges.get(node, []):
        total[child] += qty
        for n, q in _by_routes(edges, child).items():
            total[n] += q * qty
    return total


@pytest.mark.parametrize("seed", range(40))
def test_totals_match_a_walk_over_every_route(seed):
    rng = random.Random(seed)
    size = rng.randint(1, 9)
    edges = {n: [(c, rng.randint(1, 5)) for c in rng.sample(range(n + 1, size), rng.randint(0, size - n - 1))] for n in range(size)}
    assert part_library.totals(edges, 0) == dict(_by_routes(edges, 0))


@pytest.mark.parametrize("seed", range(40))
def test_reading_a_loop_ends_and_loops_are_seen(seed):
    rng = random.Random(seed)
    size = rng.randint(2, 7)
    edges = {n: [(c, 1) for c in rng.sample(range(size), rng.randint(0, size))] for n in range(size)}
    got = part_library.totals(edges, 0)
    reachable = {n for n in range(1, size) if part_library.reaches(edges, 0, n)}
    assert set(got) == reachable and all(q >= 1 for q in got.values())


def test_a_long_chain_and_many_diamonds_are_counted_quickly():
    chain = {n: [(n + 1, 1)] for n in range(5000)}
    assert part_library.totals(chain, 0)[5000] == 1
    diamonds = {n: [(n + 1, 1), (10_000 + n, 1)] for n in range(60)} | {10_000 + n: [(n + 1, 1)] for n in range(60)}
    assert part_library.totals(diamonds, 0)[60] == 2 ** 60


@pytest.mark.parametrize("seed", range(6))
async def test_after_any_mix_of_changes_the_default_is_one_of_the_files_and_reads_work(client, seed):
    rng = random.Random(seed)
    files = [await _upload(client, f"f{n}.stl") for n in range(4)]
    parts = [await _part(client, f"P{n}") for n in range(2)]
    kit = await _part(client, "Kit", "assembly", of=[(p, n + 1) for n, p in enumerate(parts)])
    for _ in range(25):
        p, some = rng.choice(parts), rng.sample(files, rng.randint(0, len(files)))
        action = rng.choice(["link", "link", "default", "default", "name", "delete"])
        if action == "link":
            await _files(client, p, *some)
        elif action == "default":
            await client.patch(f"{API}/{p}", json={"default_file_id": rng.choice([*files, None])})
        elif action == "name" and files:
            await client.put(f"/api/v1/files/{rng.choice(files)}/parts", json={"parts": [{"name": rng.choice(["P0", "P1"])}]})
        elif action == "delete" and len(files) > 1 and rng.random() < 0.3:
            gone = files.pop(rng.randrange(len(files)))
            assert (await client.delete(f"/api/v1/files/{gone}")).status_code == 200
        listed = {x["id"]: x for x in (await client.get(API)).json()}
        for pid in parts:
            mine = [f["file_id"] for f in listed[pid]["files"]]
            assert listed[pid]["default_file_id"] in [None, *mine]
            assert sum(f["is_default"] for f in listed[pid]["files"]) <= 1
        lines = await _lines(client, kit)
        assert [li["quantity"] for li in lines] == [1, 2]
        for li in lines:
            mine, default = [f["file_id"] for f in li["files"]], listed[li["part_id"]]["default_file_id"]
            assert li["file_id"] == (default or (mine[0] if len(mine) == 1 else None))


# ---------- projects ----------

async def _project(client) -> int:
    r = await client.post("/api/v1/projects", json={"name": "Order", "customer": ""})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_a_project_remembers_the_part_and_outlives_it(client):
    f = await _upload(client, "a.stl")
    lid = await _part(client, "Lid", files=[f])
    pin = await _part(client, "Pin")
    screw = await _part(client, "Screw", "purchased")
    pr = await _project(client)
    item = (await client.post(f"/api/v1/projects/{pr}/items", json={"file_id": f, "quantity": 2, "library_part_id": lid})).json()
    assert (item["library_part_id"], item["part_name"]) == (lid, "Lid")
    for pid, name in ((pin, "Pin"), (screw, "Screw")):
        r = await client.post(f"/api/v1/projects/{pr}/parts", json={"name": name, "quantity": 3, "library_part_id": pid})
        assert r.status_code == 201 and r.json()["needs_file"] is (pid == pin), r.text
    await client.patch(f"{API}/{lid}", json={"name": "Top lid"})
    project = (await client.get(f"/api/v1/projects/{pr}")).json()
    assert project["items"][0]["part_name"] == "Top lid"
    assert [(p["name"], p["library_part_id"], p["needs_file"]) for p in project["parts"]] == [("Pin", pin, True), ("Screw", screw, False)]
    updated = await client.put(f"/api/v1/projects/{pr}/parts/{project['parts'][0]['id']}", json={"quantity": 4})
    assert (updated.json()["quantity"], updated.json()["needs_file"]) == (4, True)

    for pid in (lid, pin, screw):
        assert (await client.delete(f"{API}/{pid}")).status_code == 200
    project = (await client.get(f"/api/v1/projects/{pr}")).json()
    assert [(i["file_id"], i["quantity"], i["library_part_id"], i["part_name"]) for i in project["items"]] == [(f, 2, None, None)]
    assert [(p["name"], p["library_part_id"], p["needs_file"]) for p in project["parts"]] == [("Pin", None, False), ("Screw", None, False)]
    # a part deleted while the Builder still showed it doesn't stop the save
    r = await client.post(f"/api/v1/projects/{pr}/parts", json={"name": "Pin", "library_part_id": pin})
    assert r.status_code == 201 and r.json()["library_part_id"] is None


async def test_review_notes_a_part_without_a_file_and_blocks_nothing_for_it(client):
    pin = await _part(client, "Pin")
    screw = await _part(client, "Screw", "purchased")
    pr = await _project(client)

    async def checks():
        return (await client.get(f"/api/v1/projects/{pr}/review")).json()["checks"]
    before = await checks()
    for pid, name in ((pin, "Pin"), (screw, "Screw")):
        await client.post(f"/api/v1/projects/{pr}/parts", json={"name": name, "library_part_id": pid})
    added = [c for c in await checks() if c not in before]
    assert [(c["level"], c["tab"], c["message"]) for c in added] == [("note", "details", "Pin has no file yet, so nothing here prints it")]
