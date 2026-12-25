"""The "hold on warning" switch (on by default) in both creation flows, and releasing a held job."""
from app.models import Job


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

    released = await client.post(url)

    assert released.status_code == 200, released.text
    assert released.json()["warning_held"] is False
    async with session_factory() as s:
        assert (await s.get(Job, job_id)).warning_held is False
