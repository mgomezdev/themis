"""BIZ-411 over HTTP: the job and printer dispatch explainers."""
from unittest.mock import MagicMock

import pytest

from app.models import Job, UploadedFile
from app.services.printer_manager import printer_manager
from app.services.queue_engine import QueueEngine


@pytest.fixture
def queue_engine(monkeypatch, session_factory):
    engine = QueueEngine(session_factory, printer_manager, MagicMock())
    monkeypatch.setattr("app.api.routes.jobs.queue_engine", engine)
    monkeypatch.setattr("app.api.routes.printers.queue_engine", engine)
    yield engine
    engine._executor.shutdown(wait=False)


async def _job(session_factory):
    async with session_factory() as s:
        f = UploadedFile(original_filename="a.3mf", stored_path="/x/a.3mf", plates=[], uploaded_at="t")
        s.add(f)
        await s.flush()
        j = Job(uploaded_file_id=f.id, plate_number=1, queue_position=1.0, status="queued", created_at="t", updated_at="t")
        s.add(j)
        await s.commit()
        return j.id


async def test_job_dispatch_lists_every_printer(client, session_factory, create_printer, queue_engine):
    pid = await create_printer(name="Atlas")
    job_id = await _job(session_factory)
    r = await client.get(f"/api/v1/jobs/{job_id}/dispatch")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["job_id"], body["status"], body["job_reason"]) == (job_id, "queued", None)
    assert body["printers"] == [{"printer_id": pid, "printer_name": "Atlas", "eligible": False, "rule": "target", "level": "job",
                                 "reason": "Not a target for this job (no profile for this printer)"}]
    assert (await client.get("/api/v1/jobs/9999/dispatch")).status_code == 404


async def test_printer_dispatch_says_why_it_takes_no_work(client, create_printer, queue_engine):
    pid = await create_printer(name="Atlas")
    r = await client.get(f"/api/v1/printers/{pid}/dispatch")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["printer_id"], body["eligible"], body["next_job_id"], body["jobs"]) == (pid, False, None, [])
    assert body["rule"] in {"offline", "unconfigured"} and body["reason"]
    assert (await client.get("/api/v1/printers/9999/dispatch")).status_code == 404
