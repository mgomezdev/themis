"""Job names, and reprinting a finished job that belongs to no project."""
from unittest.mock import patch

from sqlalchemy import select

from app.models import Job, JobPrinterConfig, Project, UploadedFile
from app.services import job_details, print_snapshot

_T = "2026-01-01T00:00:00"


async def _finish(session_factory, job_id: int, status: str = "complete", **fields) -> None:
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status = status
        for k, v in fields.items():
            setattr(job, k, v)
        await s.commit()


async def _reprint(client, job_id: int):
    with patch("app.api.routes.jobs.queue_engine"):
        return await client.post(f"/api/v1/jobs/{job_id}/reprint")


async def _configs(session_factory, job_id: int) -> list[JobPrinterConfig]:
    async with session_factory() as s:
        return list((await s.execute(select(JobPrinterConfig).where(JobPrinterConfig.job_id == job_id))).scalars())


async def test_name_is_trimmed_returned_everywhere_and_cleared_by_blank(client, create_job):
    job_id = await create_job()
    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["name"] is None

    resp = await client.patch(f"/api/v1/jobs/{job_id}/name", json={"name": "  Cake topper v2  "})

    assert resp.status_code == 200
    for url in ("/api/v1/jobs", "/api/v1/queue"):
        assert [j["name"] for j in (await client.get(url)).json() if j["id"] == job_id] == ["Cake topper v2"]
    assert (await client.patch(f"/api/v1/jobs/{job_id}/name", json={"name": "   "})).json()["name"] is None
    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["name"] is None


async def test_name_can_be_given_at_creation_and_to_a_finished_job(client, upload_3mf, create_printer, session_factory):
    with patch("app.api.routes.jobs.queue_engine"):
        job_id = (await client.post("/api/v1/jobs", json={
            "name": "Hooks", "uploaded_file_id": await upload_3mf(),
            "printer_configs": [{"printer_id": await create_printer(), "print_profile": "0.20mm"}]})).json()["id"]
    await _finish(session_factory, job_id)
    assert (await client.get("/api/v1/jobs/history")).json()[0]["name"] == "Hooks"
    assert (await client.patch(f"/api/v1/jobs/{job_id}/name", json={"name": "Coat hooks"})).status_code == 200
    assert (await client.get("/api/v1/jobs/history")).json()[0]["name"] == "Coat hooks"


async def test_name_over_120_characters_is_refused(client, create_job):
    job_id = await create_job()
    assert (await client.patch(f"/api/v1/jobs/{job_id}/name", json={"name": "x" * 121})).status_code == 422
    assert (await client.get(f"/api/v1/jobs/{job_id}")).json()["name"] is None


async def test_reprint_queues_a_new_job_with_the_same_file_name_and_settings(client, create_job, session_factory):
    job_id = await create_job(filament_profile="Galaxy PLA", filament_type="PLA", filament_subtype="any")
    await client.patch(f"/api/v1/jobs/{job_id}/name", json={"name": "Card holder"})
    await _finish(session_factory, job_id, overrides={"brim_type": "outer_only"}, hold_on_warning=False)

    resp = await _reprint(client, job_id)

    assert resp.status_code == 201, resp.text
    new = resp.json()
    assert new["id"] != job_id and new["status"] == "queued" and new["name"] == "Card holder"
    old = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert old["status"] == "complete"
    for key in ("uploaded_file_id", "plate_number", "overrides", "hold_on_warning"):
        assert new[key] == old[key]
    [was], [now] = await _configs(session_factory, job_id), await _configs(session_factory, new["id"])
    for column in ("printer_id", "print_profile", "filament_profile", "ask_type", "ask_subtype"):
        assert getattr(now, column) == getattr(was, column)


async def test_reprint_pins_a_printer_default_profile_to_the_one_it_printed_with(client, create_job, session_factory):
    job_id = await create_job(print_profile="")
    [config] = await _configs(session_factory, job_id)
    await _finish(session_factory, job_id)
    async with session_factory() as s:
        await job_details.set_details(s, job_id, job_details.CORE_ORIGIN, {print_snapshot.FIELD: {
            "printer_id": config.printer_id, "process_profile": "0.16mm Printed"}})
        await s.commit()

    new_id = (await _reprint(client, job_id)).json()["id"]

    assert [c.print_profile for c in await _configs(session_factory, new_id)] == ["0.16mm Printed"]


async def test_reprint_is_refused_for_unfinished_project_and_lost_file_jobs(client, create_job, session_factory):
    job_id = await create_job()
    assert (await _reprint(client, job_id)).status_code == 409          # still queued

    async with session_factory() as s:
        project = Project(name="P", stage="queued", created_at=_T, updated_at=_T)
        s.add(project)
        await s.commit()
    await _finish(session_factory, job_id, project_id=project.id)
    resp = await _reprint(client, job_id)
    assert resp.status_code == 409 and "project" in resp.json()["detail"]

    await _finish(session_factory, job_id, project_id=None)
    async with session_factory() as s:
        (await s.get(UploadedFile, (await s.get(Job, job_id)).uploaded_file_id)).missing = True
        await s.commit()
    resp = await _reprint(client, job_id)
    assert resp.status_code == 409 and "gone" in resp.json()["detail"]
    assert len((await client.get("/api/v1/jobs")).json()) == 1          # none of the refusals made a job
