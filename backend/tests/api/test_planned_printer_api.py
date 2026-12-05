"""PUT /api/v1/jobs/{id}/planned-printer (BIZ-397) and GET /api/v1/fleet/forecast."""
from app.models import Job


async def test_plan_a_job_then_clear_it(client, create_printer, create_job, session_factory):
    p1 = await create_printer()
    p2 = await create_printer()
    job = await create_job(printer_id=p1)
    async with session_factory() as s:            # give it a second target
        from app.models import JobPrinterConfig
        s.add(JobPrinterConfig(job_id=job, printer_id=p2, print_profile="0.20mm"))
        await s.commit()
    r = await client.put(f"/api/v1/jobs/{job}/planned-printer", json={"printer_id": p2})
    assert r.status_code == 200, r.text
    assert r.json()["planned_printer_id"] == p2
    async with session_factory() as s:
        assert (await s.get(Job, job)).planned_printer_id == p2
    r = await client.put(f"/api/v1/jobs/{job}/planned-printer", json={"printer_id": None})
    assert r.status_code == 200 and r.json()["planned_printer_id"] is None


async def test_a_printer_that_isnt_a_target_is_refused_with_the_reason(client, create_printer, create_job, session_factory):
    p1 = await create_printer()
    p2 = await create_printer(name="Other")
    job = await create_job(printer_id=p1)
    r = await client.put(f"/api/v1/jobs/{job}/planned-printer", json={"printer_id": p2})
    assert r.status_code == 422 and "isn't one of this job's printers" in r.json()["detail"]
    async with session_factory() as s:
        assert (await s.get(Job, job)).planned_printer_id is None


async def test_a_disabled_printer_is_refused(client, create_printer, create_job, session_factory):
    p1 = await create_printer()
    job = await create_job(printer_id=p1)
    async with session_factory() as s:
        from app.models import Printer
        (await s.get(Printer, p1)).enabled = False
        await s.commit()
    r = await client.put(f"/api/v1/jobs/{job}/planned-printer", json={"printer_id": p1})
    assert r.status_code == 422 and "disabled" in r.json()["detail"]


async def test_only_a_waiting_job_can_be_planned(client, create_printer, create_job, session_factory):
    p1 = await create_printer()
    job = await create_job(printer_id=p1)
    async with session_factory() as s:
        (await s.get(Job, job)).status = "printing"
        await s.commit()
    r = await client.put(f"/api/v1/jobs/{job}/planned-printer", json={"printer_id": p1})
    assert r.status_code == 409


async def test_unknown_printer_is_404(client, create_printer, create_job):
    job = await create_job(printer_id=await create_printer())
    assert (await client.put(f"/api/v1/jobs/{job}/planned-printer", json={"printer_id": 999})).status_code == 404


async def test_deleting_a_printer_clears_plans_on_it(client, create_printer, create_job, session_factory):
    p1 = await create_printer()
    job = await create_job(printer_id=p1)
    assert (await client.put(f"/api/v1/jobs/{job}/planned-printer", json={"printer_id": p1})).status_code == 200
    r = await client.delete(f"/api/v1/printers/{p1}")
    assert r.status_code in (200, 204), r.text
    async with session_factory() as s:
        row = await s.get(Job, job)
        assert row is None or row.planned_printer_id is None


async def test_the_forecast_lists_a_lane_per_printer_with_the_queued_job(client, create_printer, create_job):
    p1 = await create_printer()
    job = await create_job(printer_id=p1)
    r = await client.get("/api/v1/fleet/forecast")
    assert r.status_code == 200, r.text
    (lane,) = [ln for ln in r.json()["lanes"] if ln["printer_id"] == p1]
    assert [i["job_id"] for i in lane["items"]] == [job] and lane["items"][0]["estimated"] is True


async def test_planning_broadcasts_the_job_so_open_timelines_refresh(client, create_printer, create_job, monkeypatch):
    from unittest.mock import AsyncMock
    from app.api.routes import jobs as jobs_routes
    p1 = await create_printer()
    job = await create_job(printer_id=p1)
    sent = AsyncMock()
    monkeypatch.setattr(jobs_routes.queue_engine, "_broadcast_cb", object(), raising=False)
    monkeypatch.setattr(jobs_routes.queue_engine, "_broadcast_job", sent)
    assert (await client.put(f"/api/v1/jobs/{job}/planned-printer", json={"printer_id": p1})).status_code == 200
    sent.assert_awaited_once_with(job)
