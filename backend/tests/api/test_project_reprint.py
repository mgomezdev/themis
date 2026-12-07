"""Reprint a project exactly: a new `planning` project with the picked items, their groups copied, and each item's filament and
printer prefilled from the snapshot saved when it printed (or, without one, the item's own ask)."""
import pytest
from sqlalchemy import select

from app.models import Job, JobPrinterConfig, Printer, Project, ProjectGroup, ProjectGroupTarget, ProjectItem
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
    assert row["settings_as_printed"] is True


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
    assert (row["source"], row["printer_name"], row["model_uuid"], row["process_profile"]) == ("item", "A", None, None)  # its model then is unknown
    assert row["settings_as_printed"] is False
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
    ("twice", 422),
    ("other_item", 404),
])
async def test_bad_picks_are_refused_and_nothing_is_created(client, upload_3mf, create_printer, session_factory, tmp_path, body, status):
    pid, item, *_ = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)
    if body == "other_item":
        other = (await client.post("/api/v1/projects", json={"name": "Other"})).json()["id"]
        fid = await upload_3mf(filename="o.stl", data=b"solid o\nendsolid\n")
        foreign = (await client.post(f"/api/v1/projects/{other}/items", json={"file_id": fid, "quantity": 1})).json()["id"]
        body = {"items": [{"item_id": foreign, "quantity": 1}]}
    elif body == "twice":
        body = {"items": [{"item_id": item, "quantity": 1}, {"item_id": item, "quantity": 2}]}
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


BLACK = {"model_filament": None, "slot": 3, "manufacturer": "Elegoo", "type": "PETG", "subtype": "standard", "color": "#000000"}


def _ask(**kw):
    return {"manufacturer": None, "type": None, "subtype": None, "color": None, **kw}


async def _add_item(client, upload_3mf, pid, name, **body):
    fid = await upload_3mf(filename=name, data=f"solid {name}\nendsolid\n".encode())
    return (await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": fid, "quantity": 1, **body})).json()["id"]


async def _job_for(session_factory, pid, like_job, item, printer, status="complete"):
    """Another job of the project that printed `item` on `printer`."""
    async with session_factory() as s:
        src = await s.get(Job, like_job)
        job = Job(uploaded_file_id=src.uploaded_file_id, plate_number=1, project_id=pid, status=status, printed_on_printer_id=printer,
                  project_item_quantities=f'{{"{item}": 1}}', created_at="2026-12-02", updated_at="2026-12-02")
        s.add(job)
        await s.commit()
        return job.id


async def test_on_a_two_colour_plate_each_item_keeps_the_colour_its_ask_picked_when_it_printed(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """The item's ask was edited to the other loaded colour after printing; the reprint still carries the one it printed in."""
    pid, item, job_id, a, _ = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)
    await _snapshot(session_factory, job_id, a, filaments=[dict(SILK), dict(BLACK)],
                    item_asks={str(item): _ask(type="PLA", subtype="silk")})
    async with session_factory() as s:
        src = await s.get(ProjectItem, item)
        src.ask_type, src.ask_subtype = "PETG", "any"
        await s.commit()

    (row,) = (await client.get(f"/api/v1/projects/{pid}/reprint")).json()["items"]
    assert (row["source"], row["filament"]) == ("snapshot", {"manufacturer": "Polymaker", "type": "PLA", "subtype": "silk",
                                                             "color": "#C0C0C0"})

    await _snapshot(session_factory, job_id, a, filaments=[dict(SILK), dict(BLACK)], item_asks={str(item): _ask()})
    (row,) = (await client.get(f"/api/v1/projects/{pid}/reprint")).json()["items"]
    assert (row["source"], row["filament"]["type"], row["printer_name"]) == ("no_match", "PETG", "A")   # own ask, said so


async def test_the_colour_map_comes_back_asking_for_exactly_what_fed_each_colour_on_any_printer_of_the_model(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """Configured loose ("PLA any") and pinned to slots of printer A; the reprint may land on another printer of the model, so each
    colour asks for the exact printed filament and no slot pin survives."""
    fmap = [{"model_filament": 1, "tool_index": 2, "filament_type": "PLA", "filament_subtype": "any"},
            {"model_filament": 2, "filament_type": "PETG", "filament_subtype": "any"}]
    pid, item, job_id, a, _ = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)
    await _snapshot(session_factory, job_id, a, filament_map=fmap, filament_profile="Polymaker PLA Silk",
                    filaments=[dict(SILK, model_filament=1), dict(BLACK, model_filament=2)])

    r = await client.post(f"/api/v1/projects/{pid}/reprint", json={"items": [{"item_id": item, "quantity": 1}]})
    _, _, targets, _ = await _rows(session_factory, r.json()["id"])
    assert [(t.target_key, t.filament_map, t.filament_profile) for t in targets] == [("model:model-cc1", [
        {"model_filament": 1, "filament_manufacturer": "Polymaker", "filament_type": "PLA", "filament_subtype": "silk",
         "filament_color": "#C0C0C0"},
        {"model_filament": 2, "filament_manufacturer": "Elegoo", "filament_type": "PETG", "filament_subtype": "standard",
         "filament_color": "#000000"}], "Polymaker PLA Silk")]


async def test_a_colour_map_whose_printed_filament_is_not_on_record_keeps_the_groups_own_settings(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a, b = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)
    await _snapshot(session_factory, job_id, a, filament_map=[{"model_filament": 1}, {"model_filament": 2}],
                    filaments=[dict(SILK, model_filament=1)])
    default = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]
    await client.patch(f"/api/v1/projects/{pid}/groups/{default['id']}", json={"targets": [{"target_key": str(b), "process_profile": "p"}]})

    (row,) = (await client.get(f"/api/v1/projects/{pid}/reprint")).json()["items"]
    assert row["settings_as_printed"] is False
    r = await client.post(f"/api/v1/projects/{pid}/reprint", json={"items": [{"item_id": item, "quantity": 1}]})
    _, _, targets, _ = await _rows(session_factory, r.json()["id"])
    assert [(t.target_key, t.process_profile) for t in targets] == [(str(b), "p")]


async def test_items_of_one_group_that_printed_differently_keep_the_groups_own_targets(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a, b = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)
    other = await _add_item(client, upload_3mf, pid, "lid.stl")
    other_job = await _job_for(session_factory, pid, job_id, other, b)
    await _snapshot(session_factory, other_job, b, printer_name="B", process_profile="0.28mm Draft")
    default = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]
    assert (await client.patch(f"/api/v1/projects/{pid}/groups/{default['id']}", json={
        "targets": [{"target_key": str(a), "process_profile": "p-a"}, {"target_key": str(b), "process_profile": "p-b"}]})).status_code == 200
    own_targets = [(str(a), "p-a"), (str(b), "p-b")]
    rows = (await client.get(f"/api/v1/projects/{pid}/reprint")).json()["items"]
    assert [r["settings_as_printed"] for r in rows] == [False, False]                 # the dialog must not claim "as printed"

    r = await client.post(f"/api/v1/projects/{pid}/reprint", json={"items": [{"item_id": item, "quantity": 1},
                                                                             {"item_id": other, "quantity": 1}]})
    items, groups, targets, _ = await _rows(session_factory, r.json()["id"])
    assert len(groups) == 1
    assert sorted((t.target_key, t.process_profile) for t in targets) == own_targets      # no one printer forced on both
    assert [(i.ask_type, i.ask_subtype) for i in items] == [("PLA", "silk"), ("PLA", "silk")]   # filaments still as printed


async def test_every_group_comes_along_with_its_settings_and_an_ungrouped_item_lands_in_the_default_one(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a, b = await _printed_project(client, upload_3mf, create_printer, session_factory, tmp_path)
    boxed = await _add_item(client, upload_3mf, pid, "box.stl")
    loose = await _add_item(client, upload_3mf, pid, "loose.stl")
    async with session_factory() as s:
        g = ProjectGroup(project_id=pid, name="Big boxes", sort_order=1, is_default=False, strategy="pool", envelope_x=120.0,
                         envelope_y=80.0, mix_colours=True, max_parts=5, overrides={"wall_loops": "5"})
        s.add(g)
        await s.flush()
        s.add(ProjectGroupTarget(group_id=g.id, target_key=str(b), process_profile="0.24mm Box", sort_order=0))
        (await s.get(ProjectItem, boxed)).group_id = g.id
        (await s.get(ProjectItem, loose)).group_id = None
        await s.commit()
    await _snapshot(session_factory, await _job_for(session_factory, pid, job_id, loose, a), a)   # printed like `item`

    r = await client.post(f"/api/v1/projects/{pid}/reprint", json={"items": [
        {"item_id": i, "quantity": 1} for i in (item, boxed, loose)]})

    assert r.status_code == 201, r.text
    items, groups, targets, _ = await _rows(session_factory, r.json()["id"])
    default = next(g for g in groups if g.is_default)
    boxes = next(g for g in groups if not g.is_default)
    assert (boxes.name, boxes.strategy, boxes.envelope_x, boxes.envelope_y, boxes.mix_colours, boxes.max_parts, boxes.overrides) == (
        "Big boxes", "pool", 120.0, 80.0, True, 5, {"wall_loops": "5"})
    assert [(t.target_key, t.process_profile) for t in targets if t.group_id == boxes.id] == [(str(b), "0.24mm Box")]
    assert [t.target_key for t in targets if t.group_id == default.id] == ["model:model-cc1"]
    assert [i.group_id for i in items] == [default.id, boxes.id, default.id]
    assert len(groups) == 2

    alone = await client.post(f"/api/v1/projects/{pid}/reprint", json={"items": [{"item_id": loose, "quantity": 1}]})
    _, groups, targets, _ = await _rows(session_factory, alone.json()["id"])
    assert [t.target_key for t in targets] == ["model:model-cc1"]                 # the default group's printed setup, not empty


async def test_a_real_print_start_is_what_the_reprint_prefills(client, upload_3mf, create_printer, session_factory, tmp_path):
    """End to end: the queue's own print start writes the snapshot; the reprint reads it back."""
    from app.services.queue_engine import QueueEngine
    from app.services.slicer_service import SlicerService
    from tests.services.test_queue_engine import _make_mock_printer_manager
    from unittest.mock import MagicMock

    pid, item, job_id, a, _ = await _setup(client, upload_3mf, create_printer, tmp_path)
    async with session_factory() as s:
        printer = await s.get(Printer, a)
        printer.model_uuid = "model-cc1"
        printer.loaded_filaments = [{"type": "PETG", "subtype": "HF", "color": "#FF0000", "manufacturer": "Elegoo"}]
        config = (await s.execute(select(JobPrinterConfig).where(JobPrinterConfig.job_id == job_id,
                                                                 JobPrinterConfig.printer_id == a))).scalar_one()
        config.print_profile = "0.20mm Standard"
        await s.commit()
    engine = QueueEngine(session_factory, _make_mock_printer_manager([a]), MagicMock(spec=SlicerService))
    assert await engine.mark_printing(job_id, a, origin="core")
    await _printed(session_factory, job_id, a)

    (row,) = (await client.get(f"/api/v1/projects/{pid}/reprint")).json()["items"]
    assert (row["source"], row["printer_name"], row["model_uuid"], row["process_profile"]) == (
        "snapshot", "A", "model-cc1", "0.20mm Standard")
    assert row["filament"] == {"manufacturer": "Elegoo", "type": "PETG", "subtype": "HF", "color": "#FF0000"}


async def test_a_real_two_colour_print_start_records_each_items_ask_so_each_reprints_in_its_own_colour(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    from app.services.queue_engine import QueueEngine
    from app.services.slicer_service import SlicerService
    from tests.services.test_queue_engine import _make_mock_printer_manager
    from unittest.mock import MagicMock

    pid, item, job_id, a, _ = await _setup(client, upload_3mf, create_printer, tmp_path)
    other = await _add_item(client, upload_3mf, pid, "lid.stl", filament_type="PETG", filament_subtype="any")
    fmap = [{"model_filament": 1, "filament_type": "PLA", "filament_subtype": "any"},
            {"model_filament": 2, "filament_type": "PETG", "filament_subtype": "any"}]
    async with session_factory() as s:
        src = await s.get(ProjectItem, item)
        src.ask_type, src.ask_subtype = "PLA", "any"
        (await s.get(Job, job_id)).project_item_quantities = f'{{"{item}": 1, "{other}": 1}}'
        printer = await s.get(Printer, a)
        printer.model_uuid = "model-cc1"
        printer.loaded_filaments = [{"type": "PLA", "subtype": "matte", "color": "#FFFFFF", "manufacturer": "Bambu"},
                                    {"type": "PETG", "subtype": "HF", "color": "#FF0000", "manufacturer": "Elegoo"}]
        config = (await s.execute(select(JobPrinterConfig).where(JobPrinterConfig.job_id == job_id,
                                                                 JobPrinterConfig.printer_id == a))).scalar_one()
        config.filament_map = fmap
        await s.commit()
    engine = QueueEngine(session_factory, _make_mock_printer_manager([a]), MagicMock(spec=SlicerService))
    assert await engine.mark_printing(job_id, a, origin="core")
    await _printed(session_factory, job_id, a)
    async with session_factory() as s:                                  # edited after printing: must not change the reprint
        (await s.get(ProjectItem, item)).ask_type = "PETG"
        await s.commit()

    rows = {r["item_id"]: r for r in (await client.get(f"/api/v1/projects/{pid}/reprint")).json()["items"]}
    assert rows[item]["filament"] == {"manufacturer": "Bambu", "type": "PLA", "subtype": "matte", "color": "#FFFFFF"}
    assert rows[other]["filament"] == {"manufacturer": "Elegoo", "type": "PETG", "subtype": "HF", "color": "#FF0000"}
    assert (rows[item]["source"], rows[other]["source"]) == ("snapshot", "snapshot")
