"""BIZ-353: create a project from held parts. The held parts of the picked items become items of a new `planning` project (with
their print group's settings); on the source they are released as `moved`, and the failure log links to the new project."""
from sqlalchemy import select

from app.models import Project, ProjectGroup, ProjectGroupTarget, ProjectItem
from tests.api.test_print_results import _clear, _printed, _setup
import pytest

pytestmark = pytest.mark.usefixtures("fixed_groups")


async def _held(client, upload_3mf, create_printer, session_factory, tmp_path, qty=2):
    """A project whose single item has 1 part held (failed on printers A then B). Returns (pid, item, a, b)."""
    pid, item, job_id, a, b = await _setup(client, upload_3mf, create_printer, tmp_path, qty=qty)
    await _printed(session_factory, job_id, a)
    retry = (await _clear(client, tmp_path, a, job_id, {item: 1})).json()["requeued_job_ids"][0]
    await _printed(session_factory, retry, b)
    assert (await _clear(client, tmp_path, b, retry, {item: 1})).json()["held"] == [{"project_item_id": item, "quantity": 1}]
    return pid, item, a, b


async def test_held_parts_become_a_new_project_and_are_moved_on_the_source(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, a, b = await _held(client, upload_3mf, create_printer, session_factory, tmp_path)
    await client.patch(f"/api/v1/projects/{pid}", json={"customer": "ACME", "order_type": "customer"})
    default = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]
    assert (await client.patch(f"/api/v1/projects/{pid}/groups/{default['id']}", json={
        "targets": [{"target_key": str(b), "process_profile": "0.12mm Fine"}], "overrides": {"wall_loops": 3}})).status_code == 200

    r = await client.post("/api/v1/projects/from-held", json={"items": [{"project_id": pid, "item_id": item}]})

    assert r.status_code == 201, r.text
    new = r.json()
    assert (new["name"], new["stage"], new["customer"], new["order_type"]) == ("Results — held parts", "planning", "ACME", "customer")
    async with session_factory() as s:
        src, copy = await s.get(ProjectItem, item), (await s.execute(
            select(ProjectItem).where(ProjectItem.project_id == new["id"]))).scalars().all()
        assert src.quantity_held == 0 and src.quantity_failed == 2                 # the failure history stays on the source
        assert [(c.file_id, c.quantity, c.kind, c.pack_rule, c.quantity_completed, c.quantity_failed, c.quantity_held)
                for c in copy] == [(src.file_id, 1, src.kind, src.pack_rule, 0, 0, 0)]
        group = await s.get(ProjectGroup, copy[0].group_id)
        assert group.project_id == new["id"] and group.is_default and group.overrides == {"wall_loops": "3"}
        targets = (await s.execute(select(ProjectGroupTarget).where(ProjectGroupTarget.group_id == group.id))).scalars().all()
        assert [(t.target_key, t.process_profile) for t in targets] == [(str(b), "0.12mm Fine")]   # the eligible printers came along
    log = (await client.get(f"/api/v1/projects/{pid}/failures")).json()
    assert [(e["resolution"], e["moved_to_project_id"]) for e in log] == [("requeued", None), ("moved", new["id"])]
    assert (await client.post(f"/api/v1/projects/{pid}/items/{item}/held", json={"action": "drop"})).status_code == 409


async def test_items_of_several_projects_go_into_one_internal_project_with_a_group_each(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    p1, i1, *_ = await _held(client, upload_3mf, create_printer, session_factory, tmp_path)
    p2, i2, *_ = await _held(client, upload_3mf, create_printer, session_factory, tmp_path)
    await client.patch(f"/api/v1/projects/{p1}", json={"customer": "ACME", "order_type": "customer"})

    r = await client.post("/api/v1/projects/from-held", json={
        "name": "  Fix-ups ", "items": [{"project_id": p1, "item_id": i1}, {"project_id": p2, "item_id": i2}]})

    assert r.status_code == 201, r.text
    assert (r.json()["name"], r.json()["customer"], r.json()["order_type"]) == ("Fix-ups", "", "internal")
    async with session_factory() as s:
        items = (await s.execute(select(ProjectItem).where(ProjectItem.project_id == r.json()["id"]))).scalars().all()
        groups = {g.id: g for g in (await s.execute(select(ProjectGroup).where(ProjectGroup.project_id == r.json()["id"]))).scalars()}
        assert len(items) == 2 and len({i.group_id for i in items}) == 2           # each source group kept apart
        assert sorted(groups[i.group_id].name for i in items) == ["Default Group", "Results · Default Group"]
        assert "Results (#" in (await s.get(Project, r.json()["id"])).notes


@pytest.mark.parametrize("pick, status", [({"project_id": 999, "item_id": 1}, 404), ("wrong_project", 404), ("not_held", 409)])
async def test_unknown_items_and_items_with_nothing_held_are_refused_and_nothing_is_created(
        client, upload_3mf, create_printer, session_factory, tmp_path, pick, status):
    pid, item, *_ = await _held(client, upload_3mf, create_printer, session_factory, tmp_path)
    other = (await client.post("/api/v1/projects", json={"name": "Other"})).json()["id"]
    if pick == "wrong_project":
        pick = {"project_id": other, "item_id": item}
    elif pick == "not_held":
        await client.post(f"/api/v1/projects/{pid}/items/{item}/held", json={"action": "drop"})
        pick = {"project_id": pid, "item_id": item}

    r = await client.post("/api/v1/projects/from-held", json={"items": [pick]})

    assert r.status_code == status
    async with session_factory() as s:
        assert len((await s.execute(select(Project))).scalars().all()) == 2
    assert (await client.post("/api/v1/projects/from-held", json={"items": []})).status_code == 422
