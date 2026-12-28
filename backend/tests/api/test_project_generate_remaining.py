"""Generate with `only_remaining`: copies already printed, queued, printing or held are not made again."""
import json

import pytest
from sqlalchemy import select, update

from app.models import Job, JobItemFailure, ProjectItem
from tests.api.test_project_groups import _generate, _groups, _item, _project

pytestmark = pytest.mark.usefixtures("fixed_groups")


async def _setup(client, upload_3mf, *quantities):
    pid = await _project(client)
    (group,) = await _groups(client, pid)
    await client.patch(f"/api/v1/projects/{pid}/groups/{group['id']}", json={"targets": [{"target_key": "any"}]})
    items = [await _item(client, upload_3mf, pid, f"part{n}.stl", qty=q) for n, q in enumerate(quantities)]
    return pid, items


async def _planned(session_factory, job_ids) -> dict[int, int]:
    out: dict[int, int] = {}
    async with session_factory() as s:
        for job in (await s.execute(select(Job).where(Job.id.in_(job_ids)))).scalars():
            for key, qty in json.loads(job.project_item_quantities).items():
                out[int(key)] = out.get(int(key), 0) + qty
    return out


@pytest.mark.parametrize("status,outcome,counts", [
    ("queued", None, True), ("blocked", None, True), ("sliced", None, True), ("slicing", None, True),
    ("uploading", None, True), ("printing", None, True), ("paused", None, True), ("complete", None, True),
    ("complete", "reviewed", False), ("failed", None, False), ("cancelled", None, False),
])
async def test_only_copies_not_on_a_live_plate_are_made(client, upload_3mf, session_factory, tmp_path, status, outcome, counts):
    pid, (item,) = await _setup(client, upload_3mf, 5)
    async with session_factory() as s:
        fid = (await s.get(ProjectItem, item["id"])).file_id
        s.add(Job(uploaded_file_id=fid, plate_number=1, status=status, outcome=outcome, project_id=pid,
                  project_item_quantities=json.dumps({item["id"]: 2}), created_at="x", updated_at="x"))
        await s.commit()
    r = await _generate(client, pid, tmp_path, only_remaining=True)
    assert r.status_code == 200, r.text
    assert await _planned(session_factory, [j["id"] for j in r.json()["jobs"]]) == {item["id"]: 3 if counts else 5}


async def test_printed_and_held_copies_are_left_out_while_all_makes_everything(client, upload_3mf, session_factory, tmp_path):
    pid, (done, part) = await _setup(client, upload_3mf, 2, 6)
    async with session_factory() as s:
        await s.execute(update(ProjectItem).where(ProjectItem.id == done["id"]).values(quantity_completed=2))
        await s.execute(update(ProjectItem).where(ProjectItem.id == part["id"]).values(
            quantity_completed=1, quantity_failed=2, quantity_held=2))
        await s.commit()
    r = await _generate(client, pid, tmp_path, only_remaining=True)
    assert r.status_code == 200, r.text
    assert await _planned(session_factory, [j["id"] for j in r.json()["jobs"]]) == {part["id"]: 3}

    again = await _generate(client, pid, tmp_path, only_remaining=True)     # those are queued now
    assert again.status_code == 409 and "Nothing left" in again.json()["detail"], again.text

    everything = await _generate(client, pid, tmp_path)
    assert await _planned(session_factory, [j["id"] for j in everything.json()["jobs"]]) == {done["id"]: 2, part["id"]: 6}


@pytest.mark.parametrize("row,outcome,left", [
    (None, None, 3),                                                        # failed, plate not cleared yet: clearing requeues it
    (dict(quantity_failed=2, resolution="requeued", requeue_pending=2), "reviewed", 3),     # waiting to be repacked
    (dict(quantity_failed=2, resolution="dropped"), "reviewed", 3),
    (dict(quantity_failed=2, resolution="moved"), "reviewed", 3),
    (dict(quantity_failed=2, resolution="requeued"), "reviewed", 5),        # repacked: its new jobs (none here) are what count
])
async def test_failed_parts_the_results_flow_owns_are_not_made_again(client, upload_3mf, create_printer, session_factory,
                                                                     tmp_path, row, outcome, left):
    printer = await create_printer()
    pid, (item,) = await _setup(client, upload_3mf, 5)
    async with session_factory() as s:
        fid = (await s.get(ProjectItem, item["id"])).file_id
        job = Job(uploaded_file_id=fid, plate_number=1, status="failed", outcome=outcome, project_id=pid,
                  assigned_printer_id=printer, completed_at="9999", created_at="x", updated_at="x",
                  project_item_quantities=json.dumps({item["id"]: 2}))
        s.add(job)
        await s.flush()
        if row is not None:
            s.add(JobItemFailure(job_id=job.id, project_item_id=item["id"], quantity_on_plate=2, **row))
        await s.commit()
    r = await _generate(client, pid, tmp_path, only_remaining=True)
    assert r.status_code == 200, r.text
    assert await _planned(session_factory, [j["id"] for j in r.json()["jobs"]]) == {item["id"]: left}


async def test_a_pooled_group_is_refused(client, upload_3mf, session_factory, tmp_path):
    pid, _ = await _setup(client, upload_3mf, 2)
    (group,) = await _groups(client, pid)
    await client.patch(f"/api/v1/projects/{pid}/groups/{group['id']}", json={"strategy": "pool"})
    r = await _generate(client, pid, tmp_path, only_remaining=True)
    assert r.status_code == 409 and "pooled" in r.json()["detail"], r.text


async def test_done_solo_items_in_a_pool_group_leave_nothing(client, upload_3mf, session_factory, tmp_path):
    pid, (item,) = await _setup(client, upload_3mf, 2)
    (group,) = await _groups(client, pid)
    await client.patch(f"/api/v1/projects/{pid}/groups/{group['id']}", json={"strategy": "pool"})
    async with session_factory() as s:
        await s.execute(update(ProjectItem).where(ProjectItem.id == item["id"]).values(pack_rule="solo", quantity_completed=1))
        await s.commit()
    r = await _generate(client, pid, tmp_path, only_remaining=True)
    assert r.status_code == 200, r.text
    assert await _planned(session_factory, [j["id"] for j in r.json()["jobs"]]) == {item["id"]: 1}
    again = await _generate(client, pid, tmp_path, only_remaining=True)
    assert again.status_code == 409 and "Nothing left" in again.json()["detail"], again.text
