"""Reprint a project exactly: a new `planning` project with the picked items, their groups copied, and each item's filament and
printer prefilled from the snapshot saved when it printed (or, without one, the item's own ask)."""
import pytest
from sqlalchemy import select

from app.models import Job, Printer, Project, ProjectGroup, ProjectGroupTarget, ProjectItem
from app.services import job_details, print_snapshot
from tests.api.test_print_results import _printed, _setup

pytestmark = pytest.mark.usefixtures("fixed_groups")

SILK = {"model_filament": None, "slot": 2, "manufacturer": "Polymaker", "type": "PLA", "subtype": "silk", "color": "#C0C0C0"}


async def _snapshot(session_factory, job_id, printer_id, **over):
    snap = {"printer_id": printer_id, "printer_name": "A", "model_uuid": "model-cc1", "process_profile": "0.20mm Standard",
            "job_overrides": None, "config_overrides": None, "filaments": [dict(SILK)], **over}
    async with session_factory() as s:
        await job_details.set_details(s, job_id, "core", {print_snapshot.FIELD: snap})
        await s.commit()


async def _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path, *, snapshot=True, qty=3):
    pid, item, job_id, a, b = await _setup(client, upload_3mf, create_printer, tmp_path, qty=qty)
    await _printed(session_factory, job_id, a)
    if snapshot:
        await _snapshot(session_factory, job_id, a)
    return pid, item, job_id, a, b


async def _rows(session_factory, pid):
    async with session_factory() as s:
        items = (await s.execute(select(ProjectItem).where(ProjectItem.project_id == pid).order_by(ProjectItem.sort_order))).scalars().all()
        groups = (await s.execute(select(ProjectGroup).where(ProjectGroup.project_id == pid))).scalars().all()
        targets = (await s.execute(select(ProjectGroupTarget).where(ProjectGroupTarget.group_id.in_([g.id for g in groups]))
                                   .order_by(ProjectGroupTarget.sort_order))).scalars().all()
        jobs = (await s.execute(select(Job).where(Job.project_id == pid))).scalars().all()
        return items, groups, targets, jobs


async def test_preview_shows_the_filament_printer_and_profile_it_printed_with(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a, _ = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)

    r = await client.get(f"/api/v1/projects/{pid}/reprint")

    assert r.status_code == 200, r.text
    (row,) = r.json()["items"]
    assert (row["item_id"], row["file_name"], row["quantity"], row["source"], row["job_id"]) == (item, "part.stl", 3, "snapshot", job_id)
    assert row["filament"] == {"manufacturer": "Polymaker", "type": "PLA", "subtype": "silk", "color": "#C0C0C0"}
    assert (row["printer_name"], row["model_uuid"], row["process_profile"]) == ("A", "model-cc1", "0.20mm Standard")


async def test_reprint_carries_what_printed_even_after_the_source_was_edited(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """The planted case: the source item's ask and its group's profile change after printing; the reprint keeps the printed ones."""
    pid, item, job_id, a, b = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)
    await _snapshot(session_factory, job_id, a, job_overrides={"wall_loops": "2"}, config_overrides={"sparse_infill_density": "15%"})
    default = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]
    assert (await client.patch(f"/api/v1/projects/{pid}/groups/{default['id']}", json={
        "targets": [{"target_key": str(b), "process_profile": "0.28mm Draft"}], "overrides": {"wall_loops": 3}})).status_code == 200
    async with session_factory() as s:
        src = await s.get(ProjectItem, item)
        src.ask_type, src.ask_subtype = "PLA", "any"                             # looser than what printed (silver silk)
        await s.commit()

    r = await client.post(f"/api/v1/projects/{pid}/reprint", json={"items": [{"item_id": item, "quantity": 2}]})

    assert r.status_code == 201, r.text
    new = r.json()
    assert (new["name"], new["stage"]) == ("Results — reprint", "planning")
    items, groups, targets, jobs = await _rows(session_factory, new["id"])
    async with session_factory() as s:
        src = await s.get(ProjectItem, item)
    assert [(i.file_id, i.quantity, i.kind, i.pack_rule) for i in items] == [(src.file_id, 2, src.kind, src.pack_rule)]
    assert [(i.ask_manufacturer, i.ask_type, i.ask_subtype, i.ask_color) for i in items] == [("Polymaker", "PLA", "silk", "#C0C0C0")]
    (group,) = groups
    assert group.overrides == {"wall_loops": "2"}                                # the overrides it printed with, not the edit
    assert [(t.target_key, t.process_profile, t.overrides) for t in targets] == [
        ("model:model-cc1", "0.20mm Standard", {"sparse_infill_density": "15%"})]  # what it printed on and with
    assert jobs == []                                                            # nothing queued until promoted


async def test_a_subset_with_new_quantities_leaves_the_source_untouched(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, _, a, _ = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)
    fid = await upload_3mf(filename="lid.stl", data=b"solid lid\nendsolid\n")
    extra = (await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": fid, "quantity": 4})).json()["id"]
    before = await _rows(session_factory, pid)
    before_dump = [[{c: getattr(r, c) for c in r.__table__.columns.keys()} for r in rows] for rows in before]

    r = await client.post(f"/api/v1/projects/{pid}/reprint", json={"items": [{"item_id": extra, "quantity": 1}], "name": " Lids "})

    assert r.status_code == 201, r.text
    items, *_ = await _rows(session_factory, r.json()["id"])
    assert r.json()["name"] == "Lids"
    assert [(i.file_id, i.quantity, i.ask_type) for i in items] == [(fid, 1, None)]   # only the picked item; never printed: own ask
    after = await _rows(session_factory, pid)
    assert [[{c: getattr(r, c) for c in r.__table__.columns.keys()} for r in rows] for rows in after] == before_dump


async def test_jobs_printed_before_snapshots_prefill_only_what_was_stored(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a, b = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path, snapshot=False)
    async with session_factory() as s:
        (await s.get(Job, job_id)).printed_on_printer_id = a
        (await s.get(Printer, a)).model_uuid = "model-old"
        src = await s.get(ProjectItem, item)
        src.ask_type, src.ask_subtype = "PETG", "any"
        await s.commit()
    default = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]
    await client.patch(f"/api/v1/projects/{pid}/groups/{default['id']}", json={
        "targets": [{"target_key": str(b), "process_profile": "p1"}], "overrides": {"wall_loops": 4}})

    (row,) = (await client.get(f"/api/v1/projects/{pid}/reprint")).json()["items"]
    assert (row["source"], row["printer_name"], row["model_uuid"], row["process_profile"]) == ("item", "A", "model-old", None)
    assert row["filament"] == {"manufacturer": None, "type": "PETG", "subtype": "any", "color": None}

    r = await client.post(f"/api/v1/projects/{pid}/reprint", json={"items": [{"item_id": item, "quantity": 3}]})
    items, groups, targets, _ = await _rows(session_factory, r.json()["id"])
    assert [(i.ask_type, i.ask_subtype) for i in items] == [("PETG", "any")]
    assert [g.overrides for g in groups] == [{"wall_loops": "4"}]                # the group's own settings, copied
    assert [(t.target_key, t.process_profile) for t in targets] == [(str(b), "p1")]   # the group's own targets, not a guess


async def test_a_project_that_never_printed_reprints_as_a_plain_copy(client, upload_3mf, create_printer, session_factory, tmp_path):
    """The control: no jobs, nothing invented."""
    pid = (await client.post("/api/v1/projects", json={"name": "Fresh"})).json()["id"]
    fid = await upload_3mf(filename="a.stl", data=b"solid a\nendsolid\n")
    item = (await client.post(f"/api/v1/projects/{pid}/items", json={
        "file_id": fid, "quantity": 2, "filament_type": "ASA", "filament_subtype": "standard", "filament_color": "#112233"})).json()["id"]

    (row,) = (await client.get(f"/api/v1/projects/{pid}/reprint")).json()["items"]
    assert (row["source"], row["job_id"], row["printer_name"], row["model_uuid"]) == ("item", None, None, None)

    r = await client.post(f"/api/v1/projects/{pid}/reprint", json={"items": [{"item_id": item, "quantity": 2}]})
    items, *_ = await _rows(session_factory, r.json()["id"])
    assert [(i.file_id, i.quantity, i.ask_manufacturer, i.ask_type, i.ask_subtype, i.ask_color) for i in items] == [
        (fid, 2, None, "ASA", "standard", "#112233")]


@pytest.mark.parametrize("body, status", [
    ({"items": []}, 422),
    ({"items": [{"item_id": 1, "quantity": 0}]}, 422),
    ("other_item", 404),
])
async def test_bad_picks_are_refused_and_nothing_is_created(client, upload_3mf, create_printer, session_factory, tmp_path, body, status):
    pid, item, *_ = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)
    if body == "other_item":
        other = (await client.post("/api/v1/projects", json={"name": "Other"})).json()["id"]
        fid = await upload_3mf(filename="o.stl", data=b"solid o\nendsolid\n")
        foreign = (await client.post(f"/api/v1/projects/{other}/items", json={"file_id": fid, "quantity": 1})).json()["id"]
        body = {"items": [{"item_id": foreign, "quantity": 1}]}
    async with session_factory() as s:
        count = len((await s.execute(select(Project))).scalars().all())

    r = await client.post(f"/api/v1/projects/{pid}/reprint", json=body)

    assert r.status_code == status, r.text
    async with session_factory() as s:
        assert len((await s.execute(select(Project))).scalars().all()) == count


async def test_unknown_project_is_404(client):
    assert (await client.get("/api/v1/projects/999/reprint")).status_code == 404
    assert (await client.post("/api/v1/projects/999/reprint", json={"items": [{"item_id": 1, "quantity": 1}]})).status_code == 404


async def test_a_completed_print_wins_over_a_later_failed_one_and_a_failed_one_is_used_when_nothing_completed(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a, b = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)
    async with session_factory() as s:
        done = await s.get(Job, job_id)
        retry = Job(uploaded_file_id=done.uploaded_file_id, plate_number=1, project_id=pid, status="failed", printed_on_printer_id=b,
                    project_item_quantities=done.project_item_quantities, created_at="2026-12-01", updated_at="2026-12-01")
        s.add(retry)
        await s.commit()
        retry_id = retry.id
    await _snapshot(session_factory, retry_id, b, printer_name="B", process_profile="0.28mm Draft")

    (row,) = (await client.get(f"/api/v1/projects/{pid}/reprint")).json()["items"]
    assert (row["job_id"], row["printer_name"], row["process_profile"]) == (job_id, "A", "0.20mm Standard")

    async with session_factory() as s:
        (await s.get(Job, job_id)).status = "cancelled"            # never finished: the failed print is the record
        await s.commit()
    (row,) = (await client.get(f"/api/v1/projects/{pid}/reprint")).json()["items"]
    assert (row["job_id"], row["printer_name"], row["source"]) == (retry_id, "B", "snapshot")
