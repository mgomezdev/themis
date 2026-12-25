"""The "hold on warning" switch (on by default) in both creation flows, and releasing a held job."""
import json
from unittest.mock import AsyncMock, patch

from app.models import GcodeFile, Job


async def test_a_job_and_a_project_keep_the_switch(client, upload_3mf, create_printer, session_factory):
    pid = await create_printer()
    body = {"uploaded_file_id": await upload_3mf(), "printer_configs": [
        {"printer_id": pid, "filament_type": "PETG", "filament_subtype": "any", "filament_color": "#112233"}]}
    plain = (await client.post("/api/v1/jobs", json=body)).json()
    off_job = (await client.post("/api/v1/jobs", json={**body, "hold_on_warning": False})).json()
    assert (plain["hold_on_warning"], off_job["hold_on_warning"]) == (None, False)

    project = (await client.post("/api/v1/projects", json={"name": "P"})).json()
    assert project["hold_on_warning"] is True
    off = await client.patch(f"/api/v1/projects/{project['id']}", json={"hold_on_warning": False})
    assert off.json()["hold_on_warning"] is False


async def test_release_needs_a_held_job(client, create_job, session_factory):
    job_id = await create_job()
    url = f"/api/v1/jobs/{job_id}/release-warning-hold"
    assert (await client.post(url)).status_code == 409
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.warning_held = "sliced", True
        await s.commit()
    queued = (await client.get("/api/v1/queue")).json()
    assert [e["waiting_reason"] for e in queued if e["id"] == job_id] == ["Held: slicer warning"]

    with patch("app.api.routes.jobs.queue_engine") as engine:
        engine._broadcast_job = AsyncMock()
        released = await client.post(url)

    assert released.status_code == 200, released.text
    engine.wake.assert_called_once()
    engine._broadcast_job.assert_awaited_once_with(job_id)
    assert released.json()["warning_held"] is False
    async with session_factory() as s:
        assert (await s.get(Job, job_id)).warning_held is False


async def test_deleting_the_printer_of_a_held_job_requeues_it(client, create_job, create_printer, session_factory, tmp_path):
    printer_id = await create_printer()
    job_id = await create_job(printer_id=printer_id)
    gcode = tmp_path / "held.gcode"
    gcode.write_text("G28")
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.warning_held = "sliced", True
        s.add(GcodeFile(job_id=job_id, printer_id=printer_id, path=str(gcode)))
        await s.commit()

    assert (await client.delete(f"/api/v1/printers/{printer_id}")).status_code == 204

    async with session_factory() as s:
        job = await s.get(Job, job_id)
        assert job.status in ("queued", "blocked") and job.warning_held is False


async def test_the_timeline_leaves_held_jobs_out(client, create_job, create_printer, session_factory):
    printer_id = await create_printer()
    job_id = await create_job(printer_id=printer_id)

    async def mentioned() -> bool:
        body = (await client.get("/api/v1/fleet/forecast")).json()
        return any(f'"job_id": {job_id}' in json.dumps(part) for part in (body,))
    assert await mentioned()
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.warning_held = "sliced", True
        await s.commit()
    assert not await mentioned()
