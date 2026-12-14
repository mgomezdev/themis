"""BIZ-423 §4: a project job takes the project's customer; a standalone job may name one; the customer page lists their jobs."""
from unittest.mock import patch

import pytest
from httpx import AsyncClient


@pytest.fixture(autouse=True)
def engine():
    with patch("app.api.routes.jobs.queue_engine") as mock, patch("app.api.routes.job_actions._jobs.queue_engine"):
        yield mock


async def _customer(client: AsyncClient, name: str) -> int:
    return (await client.post("/api/v1/customers", json={"name": name, "phone": "1"})).json()["id"]


async def _job(client, upload_3mf, create_printer, **extra):
    body = {"uploaded_file_id": await upload_3mf(), "plate_number": 1,
            "printer_configs": [{"printer_id": await create_printer(), "print_profile": "0.20mm"}], **extra}
    return await client.post("/api/v1/jobs", json=body)


async def test_project_job_takes_the_projects_customer(client, upload_3mf, create_printer):
    acme = await _customer(client, "Acme")
    proj = (await client.post("/api/v1/projects", json={"name": "P", "customer_id": acme, "stage": "planning"})).json()
    r = await _job(client, upload_3mf, create_printer, project_id=proj["id"])
    assert r.status_code == 201, r.text
    assert r.json()["customer_id"] == acme
    assert (await client.get(f"/api/v1/jobs/{r.json()['id']}")).json()["customer_id"] == acme
    # Naming a customer as well is refused: the project decides.
    r = await _job(client, upload_3mf, create_printer, project_id=proj["id"], customer_id=acme)
    assert r.status_code == 422


async def test_standalone_job_can_name_a_customer_or_none(client, upload_3mf, create_printer):
    acme = await _customer(client, "Acme")
    r = await _job(client, upload_3mf, create_printer, customer_id=acme)
    assert r.status_code == 201 and r.json()["customer_id"] == acme
    r = await _job(client, upload_3mf, create_printer)
    assert r.status_code == 201 and r.json()["customer_id"] is None
    assert (await _job(client, upload_3mf, create_printer, customer_id=9999)).status_code == 404


async def test_changing_the_projects_customer_moves_its_jobs(client, upload_3mf, create_printer):
    acme, bolt = await _customer(client, "Acme"), await _customer(client, "Bolt")
    proj = (await client.post("/api/v1/projects", json={"name": "P", "customer_id": acme, "stage": "planning"})).json()
    job = (await _job(client, upload_3mf, create_printer, project_id=proj["id"])).json()
    assert (await client.patch(f"/api/v1/projects/{proj['id']}", json={"customer_id": bolt})).status_code == 200
    assert (await client.get(f"/api/v1/jobs/{job['id']}")).json()["customer_id"] == bolt
    assert [j["id"] for j in (await client.get(f"/api/v1/customers/{bolt}")).json()["jobs"]] == [job["id"]]
    assert (await client.get(f"/api/v1/customers/{acme}")).json()["jobs"] == []


async def test_linking_a_job_to_a_project_sets_its_customer(client, upload_3mf, create_printer):
    acme = await _customer(client, "Acme")
    proj = (await client.post("/api/v1/projects", json={"name": "P", "customer_id": acme, "stage": "planning"})).json()
    job = (await _job(client, upload_3mf, create_printer)).json()
    r = await client.patch(f"/api/v1/jobs/{job['id']}/project", json={"project_id": proj["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["customer_id"] == acme


async def test_linking_unlinked_projects_to_a_customer_moves_their_jobs(client, upload_3mf, create_printer):
    proj = (await client.post("/api/v1/projects", json={"name": "P", "customer": "Acme", "stage": "planning"})).json()
    job = (await _job(client, upload_3mf, create_printer, project_id=proj["id"])).json()
    assert job["customer_id"] is None
    acme = await _customer(client, "Acme")
    r = await client.post("/api/v1/customers/link-projects", json={"links": [{"project_id": proj["id"], "customer_id": acme}]})
    assert r.status_code == 200, r.text
    assert (await client.get(f"/api/v1/jobs/{job['id']}")).json()["customer_id"] == acme


async def test_customer_page_lists_current_and_past_jobs_and_delete_unlinks_them(client, upload_3mf, create_printer,
                                                                                session_factory):
    from app.models import Job
    acme = await _customer(client, "Acme")
    proj = (await client.post("/api/v1/projects", json={"name": "Shop", "customer_id": acme, "stage": "planning"})).json()
    done = (await _job(client, upload_3mf, create_printer, project_id=proj["id"])).json()
    loose = (await _job(client, upload_3mf, create_printer, customer_id=acme)).json()
    other = (await _job(client, upload_3mf, create_printer)).json()
    async with session_factory() as s:
        row = await s.get(Job, done["id"])
        row.status, row.completed_at = "complete", "2026-12-01T00:00:00"
        await s.commit()
    jobs = (await client.get(f"/api/v1/customers/{acme}")).json()["jobs"]
    by_id = {j["id"]: j for j in jobs}
    assert set(by_id) == {done["id"], loose["id"]} and other["id"] not in by_id
    assert by_id[done["id"]]["status"] == "complete" and by_id[done["id"]]["project_name"] == "Shop"
    assert by_id[loose["id"]]["project_id"] is None and by_id[loose["id"]]["file_name"] == "m.3mf"
    assert (await client.delete(f"/api/v1/customers/{acme}")).status_code == 200
    async with session_factory() as s:
        assert (await s.get(Job, loose["id"])).customer_id is None
