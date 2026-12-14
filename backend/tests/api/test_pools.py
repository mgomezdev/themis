"""BIZ-362: a pool group is one queue entry; each idle printer packs the remaining parts that fit its own bed into its next plate."""
import json
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select

from app.models import Job, JobItemFailure, JobPrinterConfig, Printer
from app.services.providers import contract as c
from app.services.queue_engine import QueueEngine, _monotonic as qe_monotonic
from tests.fake_providers import FakeProjectConstructor, FakeSlicingProvider
from tests.services.test_queue_engine import _install_fake_put, _make_mock_printer_manager
from tests.slicing_env import slicing_provider

# These tests exercise packing at generate: pin new groups to "fixed" (the shipped default is "pool").
pytestmark = pytest.mark.usefixtures("fixed_groups")



class PoolPacker(FakeProjectConstructor):
    """`next_plate` fits bed_x // 100 parts (nothing below 100 mm), taken from the inputs in order."""
    def __init__(self, fail_times: int = 0, no_fit_refs: frozenset = frozenset()):
        super().__init__()
        self.next_calls: list = []
        self.fail_times = fail_times
        self.no_fit_refs = no_fit_refs            # inputs (by ref) that never fit any bed

    def next_plate(self, request, output_dir, *, max_parts=None, timeout=c.DEFAULT_PRODUCE_TIMEOUT_S, cancel=None):
        self.next_calls.append(request)
        if self.fail_times:
            self.fail_times -= 1
            raise c.ProviderError(c.ErrorCode.FAILED, "sidecar hiccup")
        room = int(request.target.bed_mm[0] // 100)
        if max_parts:
            room = min(room, max_parts)
        if room == 0 or all(inp.ref in self.no_fit_refs for inp in request.inputs):
            raise c.NothingFits("nothing fits this bed")
        consumed = {}
        for i, inp in enumerate(request.inputs):
            take = min(room, inp.quantity)
            if take:
                consumed[i] = take
                room -= take
        out = output_dir / "next.3mf"
        out.write_bytes(b"PK-next")
        return c.Artifact(out, c.ArtifactKind.PROJECT_3MF, self.identity), consumed


async def _pool_project(client, upload_3mf, printers, tmp_path, packer, qty=10):
    pid = (await client.post("/api/v1/projects", json={"name": "Pool"})).json()["id"]
    (g,) = (await client.get(f"/api/v1/projects/{pid}/groups")).json()
    r = await client.patch(f"/api/v1/projects/{pid}/groups/{g['id']}", json={
        "strategy": "pool", "targets": [{"target_key": str(p), "process_profile": "0.2"} for p in printers]})
    assert r.status_code == 200, r.text
    fid = await upload_3mf(filename="part.stl", data=b"solid part\nendsolid\n")
    item = (await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": fid, "quantity": qty})).json()["id"]
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=packer):
        r = await client.post(f"/api/v1/projects/{pid}/generate", json={})
    assert r.status_code == 200, r.text
    assert r.json()["jobs"] == []                                   # a pool is a queue entry, not jobs
    return pid, g["id"], item


async def _claim(session_factory, qe, printer_id, tmp_path, packer, slice_only=False):
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.services.providers.construction.get_project_constructor", return_value=packer), \
         slicing_provider(FakeSlicingProvider()):
        async with session_factory() as s:
            await qe._try_claim_for_printer(s, printer_id, slice_only=slice_only)
        await qe.settle_pool_packs()


def _engine(session_factory, printers):
    qe = QueueEngine(session_factory, _make_mock_printer_manager(printers), MagicMock())
    _install_fake_put(qe)
    return qe


async def _pool_jobs(session_factory, group_id):
    async with session_factory() as s:
        return (await s.execute(select(Job).where(Job.pool_group_id == group_id).order_by(Job.id))).scalars().all()


async def test_pool_group_overrides_are_copied_into_claimed_jobs(client, upload_3mf, create_printer, session_factory, tmp_path):
    printer = await create_printer(name="Pool", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, _ = await _pool_project(client, upload_3mf, [printer], tmp_path, packer, qty=2)
    response = await client.patch(f"/api/v1/projects/{pid}/groups/{gid}", json={"overrides": {"wall_loops": 4}})
    assert response.status_code == 200, response.text
    engine = _engine(session_factory, [printer])
    await _claim(session_factory, engine, printer, tmp_path, packer)
    jobs = await _pool_jobs(session_factory, gid)
    assert len(jobs) == 1
    assert jobs[0].overrides == {"wall_loops": "4"}


async def test_each_printer_gets_a_plate_sized_to_its_bed_and_nothing_is_reserved_twice(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    small = await create_printer(name="Small", bed_x_mm=180.0, bed_y_mm=180.0)
    mid = await create_printer(name="Mid", bed_x_mm=256.0, bed_y_mm=256.0)
    big = await create_printer(name="Big", bed_x_mm=350.0, bed_y_mm=350.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [small, mid, big], tmp_path, packer, qty=5)
    qe = _engine(session_factory, [small, mid, big])
    for p in (small, mid, big):
        await _claim(session_factory, qe, p, tmp_path, packer)
    jobs = await _pool_jobs(session_factory, gid)
    got = {}
    async with session_factory() as s:
        for j in jobs:
            (cfg,) = (await s.execute(select(JobPrinterConfig).where(JobPrinterConfig.job_id == j.id))).scalars().all()
            got[cfg.printer_id] = (json.loads(j.project_item_quantities)[str(item)], cfg.print_profile)
    assert got == {small: (1, "0.2"), mid: (2, "0.2"), big: (2, "0.2")}            # 1 + 2 + the 2 left (of 3 room)
    assert [i.quantity for i in packer.next_calls[-1].inputs] == [2]               # big was offered only what was left

    await _claim(session_factory, qe, small, tmp_path, packer)                      # nothing left: no new plate
    assert len(await _pool_jobs(session_factory, gid)) == 3
    stats = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"]
    assert stats == {"done": 0, "printing": 5, "left": 0}


async def test_a_printer_nothing_fits_skips_the_pool_and_claims_the_next_job(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    tiny = await create_printer(name="Tiny", bed_x_mm=90.0, bed_y_mm=90.0)
    packer = PoolPacker()
    pid, gid, _ = await _pool_project(client, upload_3mf, [tiny], tmp_path, packer)
    other = (await client.post("/api/v1/projects", json={"name": "Other"})).json()["id"]
    f2 = await upload_3mf(filename="other.stl", data=b"solid other\nendsolid\n")
    await client.post(f"/api/v1/projects/{other}/items", json={"file_id": f2, "quantity": 1})
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=FakeProjectConstructor()):
        next_job = (await client.post(f"/api/v1/projects/{other}/generate",
                                      json={"eligible_printer_ids": [tiny], "process_preset": "0.2"})).json()["jobs"][0]["id"]
    qe = _engine(session_factory, [tiny])
    await _claim(session_factory, qe, tiny, tmp_path, packer)                     # packs, learns nothing fits
    await _claim(session_factory, qe, tiny, tmp_path, packer)                     # skips the pool, takes the job
    assert await _pool_jobs(session_factory, gid) == []
    async with session_factory() as s:
        assert (await s.get(Job, next_job)).assigned_printer_id == tiny
    assert len(packer.next_calls) == 1                                            # remembered: not asked again


async def test_a_busy_pool_is_skipped_by_another_printer(client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    b = await create_printer(name="B", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, _ = await _pool_project(client, upload_3mf, [a, b], tmp_path, packer)
    qe = _engine(session_factory, [a, b])
    qe._pool_busy[gid] = a                                                        # packing for A right now
    with patch("app.services.providers.construction.get_project_constructor", return_value=packer), \
         slicing_provider(FakeSlicingProvider()):
        async with session_factory() as s:
            await qe._try_claim_for_printer(s, b)
        assert qe._pool_busy == {gid: a} and not qe._pool_tasks                   # B started no pack of its own
        await qe.settle_pool_packs()
    assert packer.next_calls == []


async def test_a_pack_error_backs_off_then_retries(client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker(fail_times=1)
    pid, gid, _ = await _pool_project(client, upload_3mf, [a], tmp_path, packer)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    assert await _pool_jobs(session_factory, gid) == [] and gid in qe._pool_backoff
    await _claim(session_factory, qe, a, tmp_path, packer)                        # still backing off
    assert len(packer.next_calls) == 1
    qe._pool_backoff[gid] = 0                                                     # backoff elapsed
    await _claim(session_factory, qe, a, tmp_path, packer)
    assert len(await _pool_jobs(session_factory, gid)) == 1


async def test_a_failed_pool_part_goes_back_into_the_pool(client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    async with session_factory() as s:
        j = await s.get(Job, job.id)
        j.status, j.assigned_printer_id = "complete", a
        (await s.get(Printer, a)).awaiting_plate_clear = True
        await s.commit()
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=packer):
        r = await client.post(f"/api/v1/printers/{a}/plate-cleared", json={
            "job_id": job.id, "results": [{"project_item_id": item, "quantity_failed": 1}]})
    assert r.status_code == 200 and r.json()["requeued_job_ids"] == []            # back in the pool, not a new job
    stats = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"]
    assert stats == {"done": 1, "printing": 0, "left": 1}


async def test_a_pool_part_that_did_not_print_goes_back_into_the_pool(client, upload_3mf, create_printer, session_factory, tmp_path):
    """BIZ-404: a yellow ("did not print") part returns to the pool like a failed one, without counting as a failure."""
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    async with session_factory() as s:
        j = await s.get(Job, job.id)
        j.status, j.assigned_printer_id = "complete", a
        j.plate_objects = {"bed": None, "objects": [{"label": "x", "footprint": None}, {"label": "y", "footprint": None}]}
        (await s.get(Printer, a)).awaiting_plate_clear = True
        await s.commit()
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=packer):
        r = await client.post(f"/api/v1/printers/{a}/plate-cleared", json={
            "job_id": job.id, "objects": [{"label": "y", "state": "not_printed", "project_item_id": item}]})
    assert r.status_code == 200 and r.json()["requeued_job_ids"] == []
    stats = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"]
    assert stats == {"done": 1, "printing": 0, "left": 1}
    assert (await client.get(f"/api/v1/projects/{pid}/failures")).json() == []


async def test_did_not_print_parts_return_to_the_pool_while_a_failure_of_the_same_part_is_held(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """BIZ-404 review: one row holds the red part and carries the yellow one; the yellow part is never held, so it is back in
    the pool at once, and stays back when the hold is dropped."""
    await client.put("/api/v1/settings/queue", json={"part_retry_limit": 1})
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    async with session_factory() as s:
        j = await s.get(Job, job.id)
        j.status, j.assigned_printer_id = "complete", a
        j.plate_objects = {"bed": None, "objects": [{"label": "x", "footprint": None}, {"label": "y", "footprint": None}]}
        (await s.get(Printer, a)).awaiting_plate_clear = True
        await s.commit()
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=packer):
        r = await client.post(f"/api/v1/printers/{a}/plate-cleared", json={"job_id": job.id, "objects": [
            {"label": "x", "state": "failed", "project_item_id": item},
            {"label": "y", "state": "not_printed", "project_item_id": item}]})
    assert r.status_code == 200, r.text
    assert r.json()["held"] == [{"project_item_id": item, "quantity": 1}]
    stats = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"]
    assert stats == {"done": 0, "printing": 0, "left": 1}          # the yellow part; the red one waits on its hold
    async with session_factory() as s:
        (await s.execute(select(JobItemFailure).where(JobItemFailure.job_id == job.id))).scalar_one().resolution = "dropped"
        await s.commit()
    stats = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"]
    assert stats["left"] == 1


async def test_a_pool_no_eligible_printer_can_take_is_reported(client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", loaded_filaments=[{"slot": 0, "type": "PETG", "subtype": "standard", "color": "#000000"}])
    packer = PoolPacker()
    pid = (await client.post("/api/v1/projects", json={"name": "Pool"})).json()["id"]
    (g,) = (await client.get(f"/api/v1/projects/{pid}/groups")).json()
    await client.patch(f"/api/v1/projects/{pid}/groups/{g['id']}", json={"strategy": "pool", "targets": [{"target_key": str(a)}]})
    fid = await upload_3mf(filename="part.stl", data=b"solid part\nendsolid\n")
    await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": fid, "quantity": 2, "filament_type": "PLA",
                                                              "filament_subtype": "any"})
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=packer):
        await client.post(f"/api/v1/projects/{pid}/generate", json={})
    (grp,) = (await client.get(f"/api/v1/projects/{pid}/groups")).json()
    assert grp["pool"]["left"] == 2 and "no eligible printer" in (grp["pool_warning"] or "")


async def test_a_solo_item_in_a_pool_is_still_generated_as_a_job_and_not_pooled(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid = (await client.post("/api/v1/projects", json={"name": "Pool"})).json()["id"]
    (g,) = (await client.get(f"/api/v1/projects/{pid}/groups")).json()
    await client.patch(f"/api/v1/projects/{pid}/groups/{g['id']}", json={"strategy": "pool", "targets": [{"target_key": str(a)}]})
    f1 = await upload_3mf(filename="part.stl", data=b"solid part\nendsolid\n")
    f2 = await upload_3mf(filename="solo.stl", data=b"solid solo\nendsolid\n")
    await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": f1, "quantity": 3})
    await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": f2, "quantity": 2, "pack_rule": "solo"})
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=packer):
        r = await client.post(f"/api/v1/projects/{pid}/generate", json={})
    assert r.status_code == 200, r.text
    assert len(r.json()["jobs"]) >= 1                                               # the Solo item is packed now
    assert r.json()["groups"][0]["pool_parts"] == 3
    async with session_factory() as s:
        assert all(j.pool_group_id is None for j in (await s.execute(select(Job))).scalars())
    (grp,) = (await client.get(f"/api/v1/projects/{pid}/groups")).json()
    assert grp["pool"] == {"done": 0, "printing": 0, "left": 3}                     # only the Split item waits in the pool


async def test_the_queue_lists_active_pools_with_their_counts_and_labels_their_plates(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, _ = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=3)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (pool,) = (await client.get("/api/v1/queue/pools")).json()
    assert {k: pool[k] for k in ("group_id", "project_id", "project_name", "done", "printing", "left", "warning")} == {
        "group_id": gid, "project_id": pid, "project_name": "Pool", "done": 0, "printing": 2, "left": 1, "warning": None}
    queued = [j for j in (await client.get("/api/v1/queue")).json() if j["pool_group_id"] == gid]
    assert len(queued) == 1


async def test_an_offline_printer_reserves_no_pool_parts(client, upload_3mf, create_printer, session_factory, tmp_path):
    """The offline (slice-only) pass must not pack a plate a printer can't print yet: the parts stay for idle printers."""
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, _ = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=3)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer, slice_only=True)
    assert packer.next_calls == [] and await _pool_jobs(session_factory, gid) == []


async def test_a_printer_waits_for_its_pool_plate_instead_of_claiming_another_job(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    other = (await client.post("/api/v1/projects", json={"name": "Other"})).json()["id"]
    f2 = await upload_3mf(filename="other.stl", data=b"solid other\nendsolid\n")
    await client.post(f"/api/v1/projects/{other}/items", json={"file_id": f2, "quantity": 1})
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=FakeProjectConstructor()):
        job = (await client.post(f"/api/v1/projects/{other}/generate",
                                 json={"eligible_printer_ids": [a], "process_preset": "0.2"})).json()["jobs"][0]["id"]
    qe = _engine(session_factory, [a])
    qe._pool_busy[999] = a                                                        # a pool is packing A's plate
    await _claim(session_factory, qe, a, tmp_path, PoolPacker())
    async with session_factory() as s:
        assert (await s.get(Job, job)).status == "queued"
    qe._pool_busy.clear()                                                         # the plate is ready: A claims again
    await _claim(session_factory, qe, a, tmp_path, PoolPacker())
    async with session_factory() as s:
        assert (await s.get(Job, job)).status != "queued"


@pytest.mark.parametrize("how", ["block", "fail_before_start"])
async def test_a_pool_plate_that_cannot_print_is_cancelled_and_its_parts_go_back(
        client, upload_3mf, create_printer, session_factory, tmp_path, how):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, _ = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=3)
    qe = _engine(session_factory, [a])
    from app.services import pools
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"):
        job_id = await pools.pack_plate(session_factory, gid, a, packer)
    (grp,) = (await client.get(f"/api/v1/projects/{pid}/groups")).json()
    assert grp["pool"]["left"] == 1
    if how == "block":
        async with session_factory() as s:
            await qe._block_job(s, await s.get(Job, job_id), "slicing failed")
    else:
        await qe._fail_job_post_slice(job_id, a, "upload failed")
    async with session_factory() as s:
        assert (await s.get(Job, job_id)).status == "cancelled"
    (grp,) = (await client.get(f"/api/v1/projects/{pid}/groups")).json()
    assert grp["pool"] == {"done": 0, "printing": 0, "left": 3}


async def test_a_printer_is_offered_the_next_filament_when_the_first_does_not_fit(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0, loaded_filaments=[
        {"slot": 0, "type": "PLA", "subtype": "standard", "color": "#000000"},
        {"slot": 1, "type": "PETG", "subtype": "standard", "color": "#000000"}])
    pid = (await client.post("/api/v1/projects", json={"name": "Pool"})).json()["id"]
    (g,) = (await client.get(f"/api/v1/projects/{pid}/groups")).json()
    await client.patch(f"/api/v1/projects/{pid}/groups/{g['id']}", json={"strategy": "pool", "targets": [{"target_key": str(a)}]})
    f1 = await upload_3mf(filename="big.stl", data=b"solid big\nendsolid\n")
    f2 = await upload_3mf(filename="small.stl", data=b"solid small\nendsolid\n")
    big = (await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": f1, "quantity": 1, "filament_type": "PLA",
                                                                      "filament_subtype": "any"})).json()["id"]
    small = (await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": f2, "quantity": 1, "filament_type": "PETG",
                                                                        "filament_subtype": "any"})).json()["id"]
    packer = PoolPacker(no_fit_refs=frozenset({f"item-{big}"}))
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=packer):
        await client.post(f"/api/v1/projects/{pid}/generate", json={})
    from app.services import pools
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"):
        job_id = await pools.pack_plate(session_factory, g["id"], a, packer)
    async with session_factory() as s:
        assert json.loads((await s.get(Job, job_id)).project_item_quantities) == {str(small): 1}
    assert [[i.ref for i in r.inputs] for r in packer.next_calls] == [[f"item-{big}"], [f"item-{small}"]]


def test_a_plate_bundle_reserves_copies_not_instances(tmp_path):
    """A 3MF plate of 3 parts per copy: 6 instances on the plate = 2 copies (as generation counts them)."""
    import contextlib as _cl
    from app.services import pools

    class Store:
        @_cl.contextmanager
        def materialize(self, key):
            yield tmp_path / key

    class Bundle(PoolPacker):
        def next_plate(self, request, output_dir, **kw):
            out = output_dir / "n.3mf"
            out.write_bytes(b"PK")
            return c.Artifact(out, c.ArtifactKind.PROJECT_3MF, self.identity), {0: 6, 1: 2}

        def plate_manifest(self, path):
            return c.PlateManifest(plates={1: {0: 6, 1: 2}}, requested={0: 9, 1: 4})   # 3 copies x 3 parts; 4 STLs

    wanted = [("kit.3mf", 3, "item-1", {"plate": 2, "rule": "together"}), ("a.stl", 4, "item-2", {})]
    _, copies = pools._next_plate(Store(), Bundle(), wanted, c.TargetPrinter((256.0, 256.0, 250.0)), None)
    assert copies == {0: 2, 1: 2}


async def test_pools_generated_back_to_back_take_distinct_places_in_the_queue(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    _, g1, _ = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=1)
    _, g2, _ = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=1)
    positions = [p["queue_position"] for p in (await client.get("/api/v1/queue/pools")).json()]
    assert len(set(positions)) == 2 and [p["group_id"] for p in (await client.get("/api/v1/queue/pools")).json()] == [g1, g2]


# ---- hardening: a failed plate never loses parts, a plate that cannot be sliced is not re-packed in a loop ----

async def _finish(session_factory, job_id, printer_id, status):
    async with session_factory() as s:
        j = await s.get(Job, job_id)
        j.status, j.assigned_printer_id = status, printer_id
        (await s.get(Printer, printer_id)).awaiting_plate_clear = True
        await s.commit()


async def test_a_failed_plate_cleared_without_results_puts_its_parts_back(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """A plain plate clear (QR code / home automation) after a FAILED print reports nothing: the plate's parts must still be
    printed, not vanish from the project."""
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    await _finish(session_factory, job.id, a, "failed")

    assert (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"]["left"] == 0   # kept until the plate is cleared
    assert (await client.post(f"/api/v1/printers/{a}/plate-cleared")).status_code == 200

    assert (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"] == {"done": 0, "printing": 0, "left": 2}
    assert (await _pool_jobs(session_factory, gid))[0].outcome == "assumed_failed"
    await _claim(session_factory, qe, a, tmp_path, packer)                       # and the printer packs them again
    jobs = await _pool_jobs(session_factory, gid)
    assert [(j.status, json.loads(j.project_item_quantities)) for j in jobs] == [
        ("failed", {str(item): 2}), ("queued", {str(item): 2})]


async def test_a_completed_plate_cleared_without_results_keeps_its_parts_reserved(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, _ = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    await _finish(session_factory, job.id, a, "complete")

    assert (await client.post(f"/api/v1/printers/{a}/plate-cleared")).status_code == 200

    assert (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"]["left"] == 0
    await _claim(session_factory, qe, a, tmp_path, packer)
    assert len(await _pool_jobs(session_factory, gid)) == 1                      # nothing is printed twice


async def test_a_failed_plate_reported_later_counts_only_its_failed_parts(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """Reporting a failed plate (1 of 2 parts was fine) settles it: one part is done, one is left — not two, not zero."""
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    await _finish(session_factory, job.id, a, "failed")
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=packer):
        r = await client.post(f"/api/v1/printers/{a}/plate-cleared", json={
            "job_id": job.id, "results": [{"project_item_id": item, "quantity_failed": 1}]})
    assert r.status_code == 200, r.text
    assert (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"] == {"done": 1, "printing": 0, "left": 1}


@pytest.mark.parametrize("how", ["slice_failure", "block", "fail_before_start"])
async def test_a_plate_that_cannot_be_sliced_is_not_packed_again_for_that_printer_at_once(
        client, upload_3mf, create_printer, session_factory, tmp_path, how):
    """Without a memory of the drop the printer would pack, slice and cancel the same plate every queue cycle: a new library
    file, a cancelled job and a notification each time."""
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    b = await create_printer(name="B", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [a, b], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a, b])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    if how == "slice_failure":
        await qe._handle_slice_failure(job.id, a, "orca exit -51")
    elif how == "block":
        async with session_factory() as s:
            await qe._block_job(s, await s.get(Job, job.id), "no machine profile")
    else:
        await qe._fail_job_post_slice(job.id, a, "upload failed")

    for _ in range(3):                                                           # later cycles: A leaves those parts alone
        await _claim(session_factory, qe, a, tmp_path, packer)
    jobs = await _pool_jobs(session_factory, gid)
    assert [j.status for j in jobs] == ["cancelled"] and len(packer.next_calls) == 1
    assert (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"]["left"] == 2   # still to print

    await _claim(session_factory, qe, b, tmp_path, packer)                       # another printer takes them
    jobs = await _pool_jobs(session_factory, gid)
    assert [j.status for j in jobs] == ["cancelled", "queued"]
    async with session_factory() as s:
        cfg = (await s.execute(select(JobPrinterConfig).where(JobPrinterConfig.job_id == jobs[1].id))).scalar_one()
        assert cfg.printer_id == b


async def test_a_dropped_plate_is_tried_again_on_that_printer_after_the_wait(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, _ = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    await qe._handle_slice_failure(job.id, a, "orca exit -51")
    await _claim(session_factory, qe, a, tmp_path, packer)
    assert len(await _pool_jobs(session_factory, gid)) == 1

    from app.services import queue_engine as qe_module
    with patch.object(qe_module, "_monotonic", return_value=qe_module._monotonic() + qe_module.POOL_RETRY_DROPPED_S + 1):
        await _claim(session_factory, qe, a, tmp_path, packer)
    assert [j.status for j in await _pool_jobs(session_factory, gid)] == ["cancelled", "queued"]


async def test_a_dropped_part_does_not_keep_the_printer_from_the_pools_other_parts(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=100.0, bed_y_mm=100.0)           # one part per plate
    packer = PoolPacker()
    pid, gid, first = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=1)
    fid = await upload_3mf(filename="other.stl", data=b"solid other\nendsolid\n")
    second = (await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": fid, "quantity": 1})).json()["id"]
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    assert json.loads(job.project_item_quantities) == {str(first): 1}
    await qe._handle_slice_failure(job.id, a, "orca exit -51")

    await _claim(session_factory, qe, a, tmp_path, packer)

    jobs = await _pool_jobs(session_factory, gid)
    assert [(j.status, json.loads(j.project_item_quantities)) for j in jobs] == [
        ("cancelled", {str(first): 1}), ("queued", {str(second): 1})]


async def test_a_failed_plate_is_not_repacked_elsewhere_before_its_plate_is_cleared(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """While the failed plate still sits on printer A someone may report what came off it; another printer repacking its parts
    in the meantime would print the good ones twice."""
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    b = await create_printer(name="B", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [a, b], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a, b])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    await _finish(session_factory, job.id, a, "failed")

    await _claim(session_factory, qe, b, tmp_path, packer)
    assert len(await _pool_jobs(session_factory, gid)) == 1                      # B takes nothing yet

    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=packer):
        r = await client.post(f"/api/v1/printers/{a}/plate-cleared", json={
            "job_id": job.id, "results": [{"project_item_id": item, "quantity_failed": 1}]})
    assert r.status_code == 200, r.text
    await _claim(session_factory, qe, b, tmp_path, packer)                       # now exactly the failed part is printed again
    jobs = await _pool_jobs(session_factory, gid)
    assert [json.loads(j.project_item_quantities) for j in jobs] == [{str(item): 2}, {str(item): 1}]
    assert (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"] == {"done": 1, "printing": 1, "left": 0}


async def test_a_plate_whose_parts_went_back_can_no_longer_be_reported_reviewed_or_requeued(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    await _finish(session_factory, job.id, a, "failed")
    assert (await client.post(f"/api/v1/printers/{a}/plate-cleared")).status_code == 200

    assert (await client.get(f"/api/v1/printers/{a}/plate-results")).json()["job_id"] is None
    late = await client.post(f"/api/v1/printers/{a}/plate-cleared", json={
        "job_id": job.id, "results": [{"project_item_id": item, "quantity_failed": 0}]})
    review = await client.put(f"/api/v1/jobs/{job.id}/outcome", json={"failures": []})
    requeue = await client.patch(f"/api/v1/jobs/{job.id}/configs", json={
        "printer_configs": [{"printer_id": a, "print_profile": "0.2"}]})
    again = await client.post(f"/api/v1/jobs/{job.id}/results", json={"results": []})
    assert (late.status_code, review.status_code, requeue.status_code, again.status_code) == (409, 409, 409, 409)

    async with session_factory() as s:
        assert (await s.get(Job, job.id)).status == "failed"
    stats = (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"]
    assert stats == {"done": 0, "printing": 0, "left": 2}                        # counted once: still to print


async def test_a_plain_clear_leaves_a_reported_or_unfinished_plate_alone(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [a], tmp_path, packer, qty=2)
    qe = _engine(session_factory, [a])
    await _claim(session_factory, qe, a, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    await _finish(session_factory, job.id, a, "failed")
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=packer):
        await client.post(f"/api/v1/printers/{a}/plate-cleared", json={
            "job_id": job.id, "results": [{"project_item_id": item, "quantity_failed": 1}]})

    assert (await client.post(f"/api/v1/printers/{a}/plate-cleared")).status_code == 200     # a later plain clear

    assert (await _pool_jobs(session_factory, gid))[0].outcome == "reviewed"
    assert (await client.get(f"/api/v1/projects/{pid}/groups")).json()[0]["pool"] == {"done": 1, "printing": 0, "left": 1}


async def test_nobody_waits_for_a_preferred_printer_that_is_out_of_the_queue_or_was_just_dropped(
        client, upload_3mf, create_printer, session_factory, tmp_path):
    """A lower-ranked printer defers to a preferred one that could take the parts — but not to one its waivers stopped, nor to
    one the pool's parts are being kept from after a dropped plate: either would stall the pool."""
    from app.models import PartWaiver
    preferred = await create_printer(name="Preferred", bed_x_mm=256.0, bed_y_mm=256.0)
    fallback = await create_printer(name="Fallback", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, item = await _pool_project(client, upload_3mf, [preferred, fallback], tmp_path, packer, qty=4)
    r = await client.patch(f"/api/v1/projects/{pid}/groups/{gid}", json={
        "printer_preference": {"entries": [preferred], "strict": False}})
    assert r.status_code == 200, r.text
    qe = _engine(session_factory, [preferred, fallback])

    await _claim(session_factory, qe, fallback, tmp_path, packer)
    assert await _pool_jobs(session_factory, gid) == []                          # the preferred printer is free: wait for it

    async with session_factory() as s:                                           # a fleet stop takes the preferred printer out
        s.add(PartWaiver(printer_id=preferred, part_key="some-other-part", failures=2, created_at="2026-01-01T00:00:00+00:00"))
        await s.commit()
    await client.put("/api/v1/settings/queue", json={"waiver_stop_at": 1})
    await _claim(session_factory, qe, fallback, tmp_path, packer)
    (first,) = await _pool_jobs(session_factory, gid)
    async with session_factory() as s:
        assert (await s.execute(select(JobPrinterConfig.printer_id).where(JobPrinterConfig.job_id == first.id))).scalar_one() == fallback

    await client.put("/api/v1/settings/queue", json={"waiver_stop_at": 0})        # back in the queue: preferred again
    async with session_factory() as s:
        (await s.get(Job, first.id)).status = "printing"
        await s.commit()
    await _claim(session_factory, qe, fallback, tmp_path, packer)
    assert len(await _pool_jobs(session_factory, gid)) == 1
    qe._pool_dropped[(gid, preferred)] = (frozenset({item}), qe_monotonic() + 600)   # a plate of this part was just dropped there
    await _claim(session_factory, qe, fallback, tmp_path, packer)
    assert len(await _pool_jobs(session_factory, gid)) == 2


@pytest.mark.parametrize("block_active", [True, False])
async def test_a_long_job_in_a_priority_timeblock_is_claimed_before_an_earlier_pool(
        client, upload_3mf, create_printer, session_factory, tmp_path, block_active):
    """BIZ-402: boosted jobs take no pool turns; without a block the pool keeps its place ahead of the job."""
    from datetime import datetime, timedelta, timezone
    from app.models import Timeblock
    a = await create_printer(name="A", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    await _pool_project(client, upload_3mf, [a], tmp_path, packer)
    other = (await client.post("/api/v1/projects", json={"name": "Other"})).json()["id"]
    f2 = await upload_3mf(filename="other.stl", data=b"solid other\nendsolid\n")
    await client.post(f"/api/v1/projects/{other}/items", json={"file_id": f2, "quantity": 1})
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=FakeProjectConstructor()):
        job = (await client.post(f"/api/v1/projects/{other}/generate",
                                 json={"eligible_printer_ids": [a], "process_preset": "0.2"})).json()["jobs"][0]["id"]
    now = datetime.now().astimezone()
    async with session_factory() as s:
        j = await s.get(Job, job)
        j.estimate_seconds, j.estimate_status = 8 * 3600, "done"
        if block_active:
            s.add(Timeblock(name="Overnight", days=list(range(7)), start_time=(now - timedelta(minutes=30)).strftime("%H:%M"),
                            end_time=(now + timedelta(minutes=30)).strftime("%H:%M"), long_job_minutes=240, enabled=True,
                            created_at=datetime.now(timezone.utc).isoformat()))
        await s.commit()
    qe = _engine(session_factory, [a])

    await _claim(session_factory, qe, a, tmp_path, packer)

    async with session_factory() as s:
        claimed = (await s.get(Job, job)).assigned_printer_id == a
    assert (claimed, len(packer.next_calls) > 0) == ((True, False) if block_active else (False, True))


async def test_a_pool_plate_is_the_projects_customers_job(client, upload_3mf, create_printer, session_factory, tmp_path):
    """BIZ-423 §4: a plate packed from a pool takes the project's customer."""
    printer = await create_printer(name="Pool", bed_x_mm=256.0, bed_y_mm=256.0)
    packer = PoolPacker()
    pid, gid, _ = await _pool_project(client, upload_3mf, [printer], tmp_path, packer, qty=2)
    acme = (await client.post("/api/v1/customers", json={"name": "Acme", "phone": "1"})).json()["id"]
    assert (await client.patch(f"/api/v1/projects/{pid}", json={"customer_id": acme})).status_code == 200
    await _claim(session_factory, _engine(session_factory, [printer]), printer, tmp_path, packer)
    (job,) = await _pool_jobs(session_factory, gid)
    assert job.customer_id == acme
