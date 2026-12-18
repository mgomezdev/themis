"""Project scenarios shared by the print-results, pool, waiver and plate-clear tests: a generated project on printers A/B, a pool
group claimed by a real QueueEngine, a printed plate, and its clear with per-part results."""
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select

from app.models import Job, Printer
from app.services.providers import contract as c
from app.services.queue_engine import QueueEngine
from tests.fake_providers import FakeProjectConstructor, FakeSlicingProvider
from tests.queue_helpers import _install_fake_put, _make_mock_printer_manager
from tests.slicing_env import slicing_provider


async def _setup(client, upload_3mf, create_printer, tmp_path, qty=3):
    """A project with one STL × qty generated onto printer A (and B eligible). Returns (project_id, item_id, job_id, a, b)."""
    a = await create_printer(name="A")
    b = await create_printer(name="B")
    pid = (await client.post("/api/v1/projects", json={"name": "Results"})).json()["id"]
    fid = await upload_3mf(filename="part.stl", data=b"solid part\nendsolid\n")
    item = (await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": fid, "quantity": qty})).json()["id"]
    r = await _generate(client, pid, tmp_path, eligible_printer_ids=[a, b], process_preset="0.20mm")
    return pid, item, r.json()["jobs"][0]["id"], a, b


async def _generate(client, pid, tmp_path, **body):
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=FakeProjectConstructor()):
        r = await client.post(f"/api/v1/projects/{pid}/generate", json=body)
    assert r.status_code == 200, r.text
    return r


async def _printed(session_factory, job_id, printer_id):
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.assigned_printer_id = "complete", printer_id
        (await s.get(Printer, printer_id)).awaiting_plate_clear = True
        await s.commit()


async def _clear(client, tmp_path, printer_id, job_id, failures: dict[int, int]):
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
         patch("app.api.routes.projects.get_project_constructor", return_value=FakeProjectConstructor()):
        return await client.post(f"/api/v1/printers/{printer_id}/plate-cleared", json={
            "job_id": job_id, "results": [{"project_item_id": k, "quantity_failed": v} for k, v in failures.items()]})


async def _project_jobs(session_factory, pid):
    async with session_factory() as s:
        return (await s.execute(select(Job).where(Job.project_id == pid).order_by(Job.id))).scalars().all()


class _Interrupted(RuntimeError):
    """The request is cut off as the repack starts (a BaseException would not survive the ASGI test transport)."""


async def _interrupted_clear(client, upload_3mf, create_printer, session_factory, tmp_path, failed=2):
    """Clear with `failed` parts failed, the process dying as the repack starts (the results and the clear are committed)."""
    from app.services import print_results
    pid, item, job_id, a, _ = await _setup(client, upload_3mf, create_printer, tmp_path)
    await _printed(session_factory, job_id, a)
    real = print_results.requeue_parts
    with patch.object(print_results, "requeue_reported", side_effect=_Interrupted):
        with pytest.raises(_Interrupted):
            await _clear(client, tmp_path, a, job_id, {item: failed})
    assert len(await _project_jobs(session_factory, pid)) == 1                 # the gap: no replacement yet
    return pid, item, job_id, a, real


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


STL = b"solid part\nendsolid\n"


def _patches(tmp_path):
    return (patch("app.config.get_library_dir", return_value=tmp_path / "library"),
            patch("app.api.routes.projects.get_project_constructor", return_value=FakeProjectConstructor()))


async def _project_job(client, upload_3mf, printers, tmp_path, name="P", qty=1):
    pid = (await client.post("/api/v1/projects", json={"name": name})).json()["id"]
    fid = await upload_3mf(filename="part.stl", data=STL)                # same bytes in every project: the same part
    item = (await client.post(f"/api/v1/projects/{pid}/items", json={"file_id": fid, "quantity": qty})).json()["id"]
    a, b = _patches(tmp_path)
    with a, b:
        r = await client.post(f"/api/v1/projects/{pid}/generate", json={"eligible_printer_ids": printers, "process_preset": "0.2"})
    assert r.status_code == 200, r.text
    return pid, item, r.json()["jobs"][0]["id"]


async def _fail_on(client, session_factory, tmp_path, job_id, printer_id, item):
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.assigned_printer_id = "complete", printer_id
        (await s.get(Printer, printer_id)).awaiting_plate_clear = True
        await s.commit()
    a, b = _patches(tmp_path)
    with a, b:
        r = await client.post(f"/api/v1/printers/{printer_id}/plate-cleared", json={
            "job_id": job_id, "results": [{"project_item_id": item, "quantity_failed": 1}]})
    assert r.status_code == 200, r.text
    return r.json()


async def _waive(client, upload_3mf, create_printer, session_factory, tmp_path):
    """Printer A fails the part in two different projects → waived. Returns (a, b, waiver_id)."""
    await client.put("/api/v1/settings/queue", json={"part_retry_limit": 5})          # keep it requeueing, never held
    a = await create_printer(name="A")
    b = await create_printer(name="B")
    for n in ("P1", "P2"):
        _, item, job = await _project_job(client, upload_3mf, [a, b], tmp_path, name=n)
        await _fail_on(client, session_factory, tmp_path, job, a, item)
    (w,) = (await client.get(f"/api/v1/printers/{a}/waivers")).json()
    return a, b, w["id"]
