"""BIZ-404: plate closeout on a plate map. The operator marks only objects that didn't succeed (red = failed, yellow = did
not print) and, on a project job, which part each one was; everything else succeeded. Yellow parts are requeued but never
counted as failures. A closeout with a red object saves a plate snapshot with the job."""
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from app.models import Job, JobItemFailure, PartWaiver, Printer, ProjectItem
from tests.api.test_print_results import _generate, _printed, _project_jobs
from tests.fake_providers import FakeProjectConstructor

pytestmark = pytest.mark.usefixtures("fixed_groups")

LABELS = ["part_id_0_copy_0", "part_id_1_copy_0", "part_id_2_copy_0"]
GEOMETRY = {"bed": {"width": 200, "depth": 200, "origin": {"x": 0, "y": 0}},
            "objects": [{"label": lb, "footprint": {"polygon": [[10 + 40 * i, 10], [40 + 40 * i, 10], [40 + 40 * i, 40]]}}
                        for i, lb in enumerate(LABELS)]}


@pytest.fixture(autouse=True)
def _data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("THEMIS_DATA_DIR", str(tmp_path / "data"))


async def _setup(client, upload_3mf, create_printer, session_factory, tmp_path, qty=3, skipped=None):
    a = await create_printer(name="A")
    b = await create_printer(name="B")
    pid = (await client.post("/api/v1/projects", json={"name": "Closeout"})).json()["id"]
    fid = await upload_3mf(filename="part.stl", data=b"solid part\nendsolid\n")
    item = (await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": fid, "quantity": qty})).json()["id"]
    r = await _generate(client, pid, tmp_path, eligible_printer_ids=[a, b], process_preset="0.20mm")
    job_id = r.json()["jobs"][0]["id"]
    await _printed(session_factory, job_id, a)
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.plate_objects, job.skipped_objects = GEOMETRY, skipped
        await s.commit()
    return pid, item, job_id, a



async def _clear(client, tmp_path, printer_id, job_id, objects=(), whole=False):
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=FakeProjectConstructor()):
        return await client.post(f"/api/v1/printers/{printer_id}/plate-cleared", json={
            "job_id": job_id, "objects": list(objects), "whole_plate_failed": whole})


def _mark(i, state, item=None):
    return {"label": LABELS[i], "state": state, "project_item_id": item}


async def _counts(session_factory, item):
    async with session_factory() as s:
        pi = await s.get(ProjectItem, item)
        return pi.quantity_completed, pi.quantity_failed, pi.quantity_held


async def test_plate_results_carries_the_plate_and_skipped_objects_start_red(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    _, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path, skipped=[LABELS[1]])
    r = (await client.get(f"/api/v1/printers/{a}/plate-results")).json()
    assert r["job_id"] == job_id and r["project_job"] is True
    assert r["bed"] == {"width": 200, "depth": 200, "origin": {"x": 0, "y": 0}}
    assert [(o["label"], o["state"], o["skipped"]) for o in r["objects"]] == [
        (LABELS[0], "ok", False), (LABELS[1], "failed", True), (LABELS[2], "ok", False)]
    assert r["objects"][0]["footprint"] == GEOMETRY["objects"][0]["footprint"]
    assert (await client.get(f"/api/v1/jobs/{job_id}/plate-results")).json() == {**r, "test_print_waiver_id": None}


async def test_red_and_yellow_marks_give_the_part_results_and_requeue_both(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path,
                                        skipped=[LABELS[0]])
    r = await _clear(client, tmp_path, a, job_id, [_mark(0, "failed", item), _mark(2, "not_printed", item)])
    assert r.status_code == 200, r.text
    assert await _counts(session_factory, item) == (1, 1, 0)        # succeeded = 3 on the plate − 1 red − 1 yellow
    new = [j for j in await _project_jobs(session_factory, pid) if j.id in r.json()["requeued_job_ids"]]
    assert [j.project_item_quantities for j in new] == [f'{{"{item}": 2}}']     # the red and the yellow part, packed again
    async with session_factory() as s:
        row = (await s.execute(select(JobItemFailure).where(JobItemFailure.job_id == job_id))).scalar_one()
        assert (row.quantity_failed, row.quantity_not_printed, row.resolution) == (1, 1, "requeued")
        closeout = (await s.get(Job, job_id)).plate_closeout
    assert closeout["objects"] == {LABELS[0]: {"state": "failed", "project_item_id": item, "skipped": True},
                                   LABELS[2]: {"state": "not_printed", "project_item_id": item, "skipped": False}}
    assert closeout["whole_plate_failed"] is False and closeout["snapshot"] is True and closeout["at"]

    log = (await client.get(f"/api/v1/projects/{pid}/failures")).json()
    assert [(e["job_id"], e["quantity_failed"], e["snapshot"]) for e in log] == [(job_id, 1, True)]
    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["plate_closeout"]["snapshot"] is True
    snap = await client.get(f"/api/v1/jobs/{job_id}/closeout/snapshot")
    assert snap.status_code == 200 and snap.headers["content-type"].startswith("image/svg+xml")
    assert "default-src 'none'" in snap.headers["content-security-policy"]
    assert snap.text.startswith("<svg") and "#e03131" in snap.text and "#f2c200" in snap.text and LABELS[1] in snap.text
    assert (await client.get(f"/api/v1/printers/{a}/plate-results")).json()["job_id"] is None     # closed out


async def test_yellow_never_counts_toward_the_retry_limit_or_waivers(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    await client.put("/api/v1/settings/queue", json={"part_retry_limit": 1, "waive_after": 1})
    pid, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path)
    r = await _clear(client, tmp_path, a, job_id, [_mark(0, "not_printed", item), _mark(1, "not_printed", item)])
    assert r.status_code == 200, r.text
    assert r.json()["held"] == [] and len(r.json()["requeued_job_ids"]) == 1       # a limit of 1 would have held a failure
    assert await _counts(session_factory, item) == (1, 0, 0)
    assert (await client.get(f"/api/v1/projects/{pid}/failures")).json() == []
    async with session_factory() as s:
        assert (await s.execute(select(func.count()).select_from(PartWaiver))).scalar() == 0
        assert (await s.get(Job, job_id)).plate_closeout["snapshot"] is False
    assert (await client.get(f"/api/v1/jobs/{job_id}/closeout/snapshot")).status_code == 404   # yellow alone: no image


async def test_red_does_count_toward_the_retry_limit_and_waivers(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """The counterpart of the yellow test: the same settings hold and waive a red part."""
    await client.put("/api/v1/settings/queue", json={"part_retry_limit": 1, "waive_after": 1})
    pid, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path)
    r = await _clear(client, tmp_path, a, job_id, [_mark(0, "failed", item)])
    assert r.json()["held"] == [{"project_item_id": item, "quantity": 1}]
    async with session_factory() as s:
        assert (await s.execute(select(func.count()).select_from(PartWaiver))).scalar() == 1


async def test_whole_plate_failed_fails_every_part_with_no_picks(client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path)
    r = await _clear(client, tmp_path, a, job_id, whole=True)
    assert r.status_code == 200, r.text
    assert await _counts(session_factory, item) == (0, 3, 0)
    async with session_factory() as s:
        closeout = (await s.get(Job, job_id)).plate_closeout
    assert closeout["whole_plate_failed"] is True and closeout["snapshot"] is True
    assert {lb: o["state"] for lb, o in closeout["objects"].items()} == {lb: "failed" for lb in LABELS}


async def test_no_marks_closes_the_plate_as_fully_succeeded(client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path)
    r = await _clear(client, tmp_path, a, job_id)
    assert r.status_code == 200 and r.json()["requeued_job_ids"] == []
    assert await _counts(session_factory, item) == (3, 0, 0)


@pytest.mark.parametrize("objects, whole, detail", [
    ([{"label": "nope", "state": "failed", "project_item_id": "ITEM"}], False, "is not on this plate"),
    ([_mark(0, "failed")], False, "pick which part"),
    ([_mark(0, "failed", 999999)], False, "Part 999999 is not on this plate"),
    ([_mark(0, "failed", "ITEM"), _mark(0, "not_printed", "ITEM")], False, "more than once"),
    ([_mark(0, "failed", "ITEM")], True, "send no objects"),
])
async def test_marks_that_do_not_fit_the_plate_are_refused(
        client, upload_3mf, create_printer, session_factory, tmp_path, objects, whole, detail):
    pid, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path)
    objects = [{**o, "project_item_id": item if o["project_item_id"] == "ITEM" else o["project_item_id"]} for o in objects]
    r = await _clear(client, tmp_path, a, job_id, objects, whole)
    assert r.status_code == 422 and detail in r.json()["detail"]
    assert await _counts(session_factory, item) == (0, 0, 0)
    async with session_factory() as s:
        assert (await s.get(Printer, a)).awaiting_plate_clear is True          # nothing recorded, plate not cleared


async def test_more_of_a_part_than_the_plate_held_is_refused(client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path, qty=2)
    r = await _clear(client, tmp_path, a, job_id, [_mark(0, "failed", item), _mark(1, "failed", item),
                                                   _mark(2, "not_printed", item)])
    assert r.status_code == 422 and "the plate held (2)" in r.json()["detail"]


async def test_history_report_with_marks_corrects_an_assumed_good_plate(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    pid, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path)
    assert (await client.post(f"/api/v1/printers/{a}/plate-cleared")).status_code == 200   # assumed good
    assert await _counts(session_factory, item) == (3, 0, 0)
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=FakeProjectConstructor()):
        r = await client.post(f"/api/v1/jobs/{job_id}/results", json={"objects": [_mark(1, "not_printed", item)]})
    assert r.status_code == 200, r.text
    assert await _counts(session_factory, item) == (2, 0, 0) and len(r.json()["requeued_job_ids"]) == 1


async def _non_project_job(session_factory, upload_3mf, printer_id, status="complete"):
    fid = await upload_3mf(filename="plain.gcode", data=b"G28\n")
    now = datetime.now(timezone.utc).isoformat()
    async with session_factory() as s:
        job = Job(uploaded_file_id=fid, plate_number=1, status=status, assigned_printer_id=printer_id,
                  plate_objects=GEOMETRY, created_at=now, updated_at=now)
        s.add(job)
        (await s.get(Printer, printer_id)).awaiting_plate_clear = True
        await s.commit()
        return job.id


async def test_a_job_outside_project_processing_takes_marks_without_parts(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A")
    job_id = await _non_project_job(session_factory, upload_3mf, a)
    r = (await client.get(f"/api/v1/printers/{a}/plate-results")).json()
    assert (r["job_id"], r["project_job"], r["parts"], len(r["objects"])) == (job_id, False, [], 3)

    bad = await _clear(client, tmp_path, a, job_id, [_mark(0, "failed", 1)])
    assert bad.status_code == 422 and "no parts" in bad.json()["detail"]
    r = await _clear(client, tmp_path, a, job_id, [_mark(0, "failed")])
    assert r.status_code == 200, r.text
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        assert job.plate_closeout["objects"] == {LABELS[0]: {"state": "failed", "project_item_id": None, "skipped": False}}
        assert job.plate_closeout["snapshot"] is True and job.outcome is None
        first_key = job.plate_closeout["snapshot_key"]
        assert (await s.execute(select(func.count()).select_from(JobItemFailure))).scalar() == 0
    assert (await client.get(f"/api/v1/printers/{a}/plate-results")).json()["job_id"] is None
    snapshots = tmp_path / "job-history" / "jobs" / str(job_id) / "closeout"     # BIZ-441: in the job history store
    first_svg = (snapshots / first_key.rpartition("/")[2]).read_bytes()
    assert (await client.get(f"/api/v1/jobs/{job_id}/closeout/snapshot")).content == first_svg

    # A second failure adds a snapshot; the first is never overwritten.
    r = await client.post(f"/api/v1/jobs/{job_id}/results", json={"objects": [_mark(1, "failed")]})
    assert r.status_code == 200, r.text
    async with session_factory() as s:
        second_key = (await s.get(Job, job_id)).plate_closeout["snapshot_key"]
    assert second_key != first_key and sorted(p.name for p in snapshots.iterdir()) == ["1.svg", "2.svg"]
    assert (snapshots / "1.svg").read_bytes() == first_svg

    # A snapshot changed outside Themis is refused, not served.
    (snapshots / "2.svg").write_bytes(b"<svg>tampered</svg>")
    assert (await client.get(f"/api/v1/jobs/{job_id}/closeout/snapshot")).status_code == 409

    # A correction from History with no red: the latest closeout has no snapshot, and the earlier ones stay.
    r = await client.post(f"/api/v1/jobs/{job_id}/results", json={"objects": [_mark(2, "not_printed")]})
    assert r.status_code == 200, r.text
    assert (await client.get(f"/api/v1/jobs/{job_id}/closeout/snapshot")).status_code == 404
    assert sorted(p.name for p in snapshots.iterdir()) == ["1.svg", "2.svg"]


async def test_a_job_outside_project_processing_closes_out_with_nothing_marked(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """The body the dialog sends when every object succeeded: the clear goes through and the closeout is kept."""
    a = await create_printer(name="A")
    job_id = await _non_project_job(session_factory, upload_3mf, a)
    r = await client.post(f"/api/v1/printers/{a}/plate-cleared",
                          json={"job_id": job_id, "objects": [], "whole_plate_failed": False})
    assert r.status_code == 200, r.text
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        assert (job.plate_closeout["objects"], job.plate_closeout["snapshot"]) == ({}, False)
        assert (await s.get(Printer, a)).awaiting_plate_clear is False
    assert (await client.get(f"/api/v1/printers/{a}/plate-results")).json()["job_id"] is None
    r = await client.post(f"/api/v1/jobs/{job_id}/results", json={"objects": []})      # the History dialog, the same body
    assert r.status_code == 200, r.text


async def test_a_job_outside_project_processing_without_marks_is_still_refused(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A")
    job_id = await _non_project_job(session_factory, upload_3mf, a)
    r = await client.post(f"/api/v1/printers/{a}/plate-cleared", json={"job_id": job_id, "results": []})
    assert r.status_code == 409


async def test_an_unfinished_job_has_no_plate_results(client, upload_3mf, create_printer, session_factory):
    a = await create_printer(name="A")
    job_id = await _non_project_job(session_factory, upload_3mf, a, status="printing")
    assert (await client.get(f"/api/v1/jobs/{job_id}/plate-results")).status_code == 409
    assert (await client.get(f"/api/v1/jobs/{job_id}/closeout/snapshot")).status_code == 404
    assert (await client.get("/api/v1/jobs/999999/plate-results")).status_code == 404


async def test_replacing_a_report_takes_back_its_did_not_print_parts_too(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """record_and_restore reverses an earlier row before applying a new one: what succeeded then excluded the yellow parts."""
    from app.services import print_results
    pid, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path)
    async with session_factory() as s:
        (await s.get(ProjectItem, item)).quantity_completed = 5      # other plates' parts: a reversal must not eat them
        job = await s.get(Job, job_id)
        await print_results.record_and_restore(s, job, a, {item: 1}, not_printed={item: 1})
        await s.commit()
    assert await _counts(session_factory, item) == (6, 1, 0)
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.outcome = print_results.ASSUMED_GOOD           # a correctable plate
        await s.execute(JobItemFailure.__table__.update().values(resolution=None))
        await print_results.record_and_restore(s, job, a, {})
        await s.commit()
    assert await _counts(session_factory, item) == (8, 0, 0)


async def test_the_snapshot_takes_the_key_as_a_query_param_for_an_img_tag():
    from app.auth import _path_allows_query_param
    assert _path_allows_query_param("/api/v1/jobs/7/closeout/snapshot")


async def test_a_snapshot_that_cannot_be_drawn_never_blocks_the_results(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    _, item, job_id, a = await _setup(client, upload_3mf, create_printer, session_factory, tmp_path)
    with patch("app.services.plate_map.render_snapshot_svg", side_effect=ValueError("footprint: zero area")):
        r = await _clear(client, tmp_path, a, job_id, [_mark(0, "failed", item)])
    assert r.status_code == 200, r.text
    assert await _counts(session_factory, item) == (2, 1, 0)
    async with session_factory() as s:
        assert (await s.get(Job, job_id)).plate_closeout["snapshot"] is False
