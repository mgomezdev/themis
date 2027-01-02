"""A request saves everything first, then touches files and wakes the queue (third-party review, Jan 2027)."""
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import files
from app.models import GcodeFile, Job, QueueConfig, SlicedVersion
from tests.conftest import make_3mf_bytes

GCODE = b"; filament used [g] = 12.5\n; estimated printing time (normal mode) = 1h 2m 3s\nG28\n"


@pytest.fixture
def commit_fails(monkeypatch):
    """Call it to make every later commit fail."""
    def arm() -> None:
        async def refuse(self):
            raise RuntimeError("disk full")
        monkeypatch.setattr(AsyncSession, "commit", refuse)
    return arm


async def _park(session_factory, tmp_path, job_id: int, printer_id: int):
    path = tmp_path / "parked.gcode"
    path.write_text("G28\n")
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.assigned_printer_id = "sliced", printer_id
        s.add(GcodeFile(job_id=job_id, printer_id=printer_id, path=str(path)))
        await s.commit()
    return path


@pytest.mark.parametrize("request_", ["cancel the job", "delete the printer"])
async def test_a_parked_gcode_outlives_a_failed_commit(client, create_job, create_printer, session_factory, tmp_path, commit_fails, request_):
    printer_id = await create_printer()
    job_id = await create_job(printer_id=printer_id)
    path = await _park(session_factory, tmp_path, job_id, printer_id)
    commit_fails()
    with patch("app.api.routes.jobs.queue_engine"), pytest.raises(RuntimeError, match="disk full"):
        if request_ == "cancel the job":
            await client.post(f"/api/v1/jobs/{job_id}/cancel")
        else:
            await client.delete(f"/api/v1/printers/{printer_id}?force=true")
    assert path.exists()


@pytest.fixture
def woken(session_factory):
    """What the jobs table holds at each wake of the queue, read over another connection."""
    import sqlite3
    db = session_factory.kw["bind"].url.database
    seen: list[tuple] = []

    def wake() -> None:
        con = sqlite3.connect(db)
        try:
            seen.extend(con.execute("SELECT status, estimate_status, estimate_seconds FROM jobs ORDER BY id").fetchall())
        finally:
            con.close()
    engine = MagicMock()
    engine.wake.side_effect = wake
    with patch("app.api.routes.jobs.queue_engine", engine):
        yield seen


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("THEMIS_LIBRARY_DIR", str(tmp_path / "library"))
    monkeypatch.setenv("THEMIS_DATA_DIR", str(tmp_path / "data"))
    return tmp_path / "library"


async def test_the_queue_wakes_to_a_presliced_job_that_already_has_its_estimate(client, library, upload_3mf, create_printer, woken):
    printer_id = await create_printer(printer_type="elegoo_centauri")
    configs = [{"printer_id": printer_id, "filament_type": "any", "filament_color": "any"}]
    made = await client.post("/api/v1/jobs", json={"uploaded_file_id": await upload_3mf("part.gcode", GCODE), "printer_configs": configs,
                                                   "confirm_unknown_eligibility": True})
    assert made.status_code == 201, made.text
    assert woken == [("queued", "done", 3723)]
    woken.clear()
    assert (await client.patch(f"/api/v1/jobs/{made.json()['id']}/configs", json={"printer_configs": configs})).status_code == 200
    assert woken == [("queued", "done", 3723)]


async def test_the_queue_wakes_to_a_model_job_whose_estimate_is_already_marked_pending(client, upload_3mf, create_printer, session_factory, woken):
    async with session_factory() as s:
        s.add(QueueConfig(id=1, estimates_enabled=True))
        await s.commit()
    printer_id = await create_printer()
    configs = [{"printer_id": printer_id, "print_profile": "0.20mm"}]
    made = await client.post("/api/v1/jobs", json={"uploaded_file_id": await upload_3mf(), "plate_number": 1, "printer_configs": configs})
    assert made.status_code == 201, made.text
    assert woken == [("queued", "pending", None)]
    woken.clear()
    await client.patch(f"/api/v1/jobs/{made.json()['id']}/configs", json={"printer_configs": configs})
    assert woken == [("queued", "pending", None)]


async def test_a_refused_manual_completion_does_not_lock_the_job(client, create_printer, create_job):
    """A 422 from building the slice request used to leave the job "already being manually completed" until a restart."""
    from fastapi import HTTPException
    printer_id = await create_printer()
    job_id = await create_job(printer_id=printer_id)
    with patch("app.api.routes.job_actions._build_slice_request", side_effect=HTTPException(422, "filament not loaded")):
        answers = [(await client.post(f"/api/v1/jobs/{job_id}/complete-manually", json={"printer_id": printer_id})).status_code for _ in range(2)]
    assert answers == [422, 422]


async def test_a_moved_file_goes_back_when_the_move_cannot_be_saved(client, library, upload_3mf, commit_fails):
    file_id = await upload_3mf("cube.3mf")
    (before,) = library.rglob("cube.3mf")
    commit_fails()
    with pytest.raises(RuntimeError, match="disk full"):
        await client.patch(f"/api/v1/files/{file_id}", json={"folder": "elsewhere"})
    assert list(library.rglob("*.3mf")) == [before]


async def test_cached_versions_go_back_too_when_the_move_cannot_be_saved(client, library, upload_3mf, session_factory, commit_fails):
    model, version = await upload_3mf("cube.3mf"), await upload_3mf("cube-sliced.3mf", make_3mf_bytes() + b"2")
    async with session_factory() as s:
        s.add(SlicedVersion(file_id=version, source_file_id=model, plate_number=1, machine_preset="m", process_preset="p",
                            filament_presets=[], artifact_kind="gcode_3mf", cache_key="k", created_at="t"))
        await s.commit()
    before = sorted(library.rglob("*.3mf"))
    assert len(before) == 2
    commit_fails()
    with patch("app.api.routes.files._move_versions_with", wraps=files._move_versions_with) as moved, pytest.raises(RuntimeError, match="disk full"):
        await client.patch(f"/api/v1/files/{model}", json={"folder": "elsewhere"})
    moved.assert_awaited_once()
    assert sorted(library.rglob("*.3mf")) == before
