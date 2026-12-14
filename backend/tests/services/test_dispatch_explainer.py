"""BIZ-411: the dispatch explainer — one verdict per printer for a job, and per job for a printer — from the same rules the
claim loop walks (so the two can't disagree)."""
from __future__ import annotations

from unittest.mock import Mock

import pytest

from app.models import Job, JobPrinterConfig, Printer, QueueConfig, UploadedFile
from app.services import dispatch_explainer, power_budget
from app.services.abstract_printer_client import PrinterCapabilities
from app.services.printer_manager import PrinterManager
from app.services.queue_engine import QueueEngine
from tests.fake_topology import declared_topology


def _client(**kw):
    c = Mock(connected=True, is_idle=True, file_upload_supported=True)
    c.serialize_state.side_effect = lambda _: {"state": "IDLE"}
    c.get_capabilities.return_value = PrinterCapabilities()
    c.dispatch_exclusion.return_value = None
    for k, v in kw.items():
        setattr(c, k, v)
    return c


PRINTERS = {
    1: dict(name="Ready"),
    2: dict(name="Small", bed_x_mm=100.0, bed_y_mm=100.0),
    3: dict(name="Off", queue_on=False),
    4: dict(name="Untargeted"),
    5: dict(name="Gated", awaiting_plate_clear=True),
}


async def _seed(factory, *, min_bed=None):
    async with factory() as s:
        s.add(QueueConfig(id=1))
        for pid, kw in PRINTERS.items():
            base = dict(topology=declared_topology(), id=pid, printer_type="bambu", connection_config={}, configured=True,
                        awaiting_plate_clear=False, default_process_profile="Standard")
            s.add(Printer(**{**base, **kw}))
        f = UploadedFile(original_filename="cube.3mf", stored_path="/x/cube.3mf", plates=[], uploaded_at="t")
        s.add(f)
        await s.flush()
        job = Job(uploaded_file_id=f.id, plate_number=1, queue_position=1.0, status="queued", created_at="t", updated_at="t",
                  min_bed_mm=min_bed)
        s.add(job)
        await s.flush()
        for pid in (1, 2, 3, 5):
            s.add(JobPrinterConfig(job_id=job.id, printer_id=pid, print_profile="Standard"))
        await s.commit()
        return job.id


async def _engine(factory, tmp_path, clients=None):
    manager = PrinterManager()
    manager.set_session_factory(factory)
    await manager.load_awaiting_plate_clear_from_db()
    await manager.load_configured_from_db()
    clients = clients or {}
    for pid in PRINTERS:
        manager.register_client(pid, clients.get(pid) or _client())
    return QueueEngine(factory, manager, Mock(_data_dir=tmp_path))


def _by_name(result):
    return {r["printer_name"]: r for r in result["printers"]}


async def test_each_printer_gets_the_first_rule_that_excludes_it(session_factory, tmp_path):
    job_id = await _seed(session_factory, min_bed={"x": 200.0, "y": 200.0, "z": None})
    engine = await _engine(session_factory, tmp_path)
    try:
        async with session_factory() as s:
            result = await dispatch_explainer.explain_job(engine, s, await s.get(Job, job_id))
        rows = _by_name(result)
        assert result["job_reason"] is None
        assert (rows["Ready"]["eligible"], rows["Ready"]["reason"]) == (True, None)
        assert (rows["Small"]["rule"], rows["Small"]["level"]) == ("bed", "job")
        assert (rows["Off"]["rule"], rows["Off"]["level"]) == ("queue_off", "printer")
        assert rows["Untargeted"]["rule"] == "target"
        assert rows["Gated"]["rule"] == "plate"
        assert result["printers"][0]["printer_name"] == "Ready"          # eligible first
    finally:
        await engine.stop()


async def test_a_plugin_reason_excludes_the_printer_in_the_explainer_and_in_dispatch(session_factory, tmp_path):
    job_id = await _seed(session_factory)
    door = _client()
    door.dispatch_exclusion.return_value = "Door open"
    engine = await _engine(session_factory, tmp_path, {1: door})
    try:
        async with session_factory() as s:
            rows = _by_name(await dispatch_explainer.explain_job(engine, s, await s.get(Job, job_id)))
        assert (rows["Ready"]["eligible"], rows["Ready"]["reason"], rows["Ready"]["rule"]) == (False, "Door open", "plugin")
        from unittest.mock import AsyncMock, patch
        with patch.object(engine, "_try_claim_for_printer", AsyncMock()) as claim, \
                patch.object(engine, "_try_resume_sliced_job", AsyncMock(return_value=False)):
            await engine._process_queue_cycle()
        claimed = {c.args[1] for c in claim.await_args_list if not c.kwargs.get("slice_only")}
        assert 1 not in claimed and 2 in claimed            # Small has no bed requirement here, so it is asked
    finally:
        await engine.stop()


async def test_the_explainer_agrees_with_what_dispatch_claims(session_factory, tmp_path):
    """A printer picks the job (claims it, or blocks it on a check made after the pick: here no slicer profile) exactly when
    the explainer calls it eligible."""
    from unittest.mock import AsyncMock, patch
    job_id = await _seed(session_factory, min_bed={"x": 200.0, "y": 200.0, "z": None})
    engine = await _engine(session_factory, tmp_path)
    try:
        async with session_factory() as s:
            eligible = {r["printer_id"] for r in (await dispatch_explainer.explain_job(engine, s, await s.get(Job, job_id)))["printers"]
                        if r["eligible"]}
            for pid in (2, 1):                     # the excluded printer first: it must not pick it; then the eligible one must
                with patch.object(engine, "_run_slice_and_print", AsyncMock()):
                    await engine._try_claim_for_printer(s, pid)
                await s.refresh(job := await s.get(Job, job_id))
                picked = job.status != "queued"
                assert picked == (pid in eligible), (pid, job.status, job.block_reason)
        assert eligible == {1}
    finally:
        await engine.stop()


async def test_a_printer_names_the_job_it_takes_next_and_why_it_skips_others(session_factory, tmp_path):
    job_id = await _seed(session_factory)
    async with session_factory() as s:
        later = Job(uploaded_file_id=(await s.get(Job, job_id)).uploaded_file_id, plate_number=2, queue_position=0.5,
                    status="queued", created_at="t", updated_at="t", not_before="2999-01-01T00:00:00+00:00")
        s.add(later)
        await s.flush()
        s.add(JobPrinterConfig(job_id=later.id, printer_id=1, print_profile="Standard"))
        await s.commit()
        later_id = later.id
    engine = await _engine(session_factory, tmp_path)
    try:
        async with session_factory() as s:
            result = await dispatch_explainer.explain_printer(engine, s, await s.get(Printer, 1))
            off = await dispatch_explainer.explain_printer(engine, s, await s.get(Printer, 3))
        assert (result["eligible"], result["next_job_id"]) == (True, job_id)
        jobs = {j["job_id"]: j for j in result["jobs"]}
        assert [j["job_id"] for j in result["jobs"]] == [later_id, job_id]       # queue order
        assert jobs[later_id]["rule"] == "job_state" and "not before" in jobs[later_id]["reason"]
        assert jobs[job_id]["name"] == "cube.3mf · plate 1"
        assert (off["eligible"], off["rule"], off["next_job_id"]) == (False, "queue_off", None)
    finally:
        await engine.stop()


async def test_no_power_slot_is_a_printer_level_reason(session_factory, tmp_path):
    job_id = await _seed(session_factory)
    async with session_factory() as s:
        (await s.get(QueueConfig, 1)).max_heating_printers = 1
        await s.commit()
    engine = await _engine(session_factory, tmp_path)
    try:
        async with session_factory() as s:
            printers = {p: await s.get(Printer, p) for p in PRINTERS}
            assert power_budget.try_reserve(4, printers, power_budget.Budget(max_printers=1))
            rows = _by_name(await dispatch_explainer.explain_job(engine, s, await s.get(Job, job_id)))
        assert (rows["Ready"]["rule"], rows["Ready"]["reason"]) == ("power", "Waiting for power slot")
    finally:
        await engine.stop()


@pytest.mark.parametrize("status, reason", [("printing", "Job is printing"), ("queued", None)])
async def test_job_state_reason(session_factory, tmp_path, status, reason):
    job_id = await _seed(session_factory)
    async with session_factory() as s:
        (await s.get(Job, job_id)).status = status
        await s.commit()
    engine = await _engine(session_factory, tmp_path)
    try:
        async with session_factory() as s:
            result = await dispatch_explainer.explain_job(engine, s, await s.get(Job, job_id))
        assert (result["job_reason"] or "").startswith(reason or "") and (result["job_reason"] is None) == (reason is None)
    finally:
        await engine.stop()
