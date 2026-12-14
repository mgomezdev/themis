"""BIZ-396: skip objects on an active print — capability-gated, labels checked against the plate and the printer, recorded on the job."""
import pytest
from unittest.mock import MagicMock

from app.enums import JobStatus
from app.models import Job
from app.plugins.mock.client import MockPrinterClient
from app.services.abstract_printer_client import PrinterCapabilities
from app.services.printer_manager import printer_manager

PLATE = {"bed": {"width": 256.0, "depth": 256.0, "origin": {"x": 0.0, "y": 0.0}},
         "objects": [{"label": "bracket_id_0_copy_0", "footprint": {"polygon": [[0, 0], [10, 0], [10, 10]]}},
                     {"label": "bracket_id_0_copy_1", "footprint": {"polygon": [[20, 0], [30, 0], [30, 10]]}},
                     {"label": "clip_id_1_copy_0", "footprint": None}]}


@pytest.fixture
async def printing(create_job, create_printer, session_factory):
    """A printer running a Themis job with an object map, driven by the mock plugin's client."""
    printer_id = await create_printer(printer_type="mock", connection_config={})
    job_id = await create_job(printer_id=printer_id)
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status, job.assigned_printer_id, job.plate_objects = JobStatus.PRINTING, printer_id, PLATE
        await s.commit()
    mock = MockPrinterClient()
    mock.start_print("bracket.gcode")
    printer_manager._clients[printer_id] = mock
    yield printer_id, job_id, mock
    printer_manager._clients.pop(printer_id, None)


async def _skipped(session_factory, job_id):
    async with session_factory() as s:
        return (await s.get(Job, job_id)).skipped_objects


async def test_lists_the_plate_with_live_states(client, printing):
    printer_id, job_id, _ = printing
    r = await client.get(f"/api/v1/printers/{printer_id}/print-objects")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["job_id"] == job_id and body["bed"]["width"] == 256.0
    assert [(o["label"], o["state"]) for o in body["objects"]] == [
        ("bracket_id_0_copy_0", "printing"), ("bracket_id_0_copy_1", "printing"), ("clip_id_1_copy_0", "printing")]


async def test_skip_reaches_the_printer_and_is_recorded_on_the_job(client, printing, session_factory):
    printer_id, job_id, mock = printing
    r = await client.post(f"/api/v1/printers/{printer_id}/skip-objects", json={"labels": ["bracket_id_0_copy_1"]})
    assert r.status_code == 200, r.text
    assert {o["label"]: o["state"] for o in r.json()["objects"]}["bracket_id_0_copy_1"] == "skipped"
    assert mock._skipped == {"bracket_id_0_copy_1"}                       # the printer was told
    assert await _skipped(session_factory, job_id) == ["bracket_id_0_copy_1"]
    # Skipping it again is refused: it's no longer printing.
    r = await client.post(f"/api/v1/printers/{printer_id}/skip-objects", json={"labels": ["bracket_id_0_copy_1"]})
    assert r.status_code == 422 and "skipped" in r.json()["detail"]
    # A second object adds to the record.
    assert (await client.post(f"/api/v1/printers/{printer_id}/skip-objects", json={"labels": ["clip_id_1_copy_0"]})).status_code == 200
    assert await _skipped(session_factory, job_id) == ["bracket_id_0_copy_1", "clip_id_1_copy_0"]


async def test_closeout_starts_skipped_objects_as_failed(client, printing, session_factory):
    printer_id, job_id, _ = printing
    await client.post(f"/api/v1/printers/{printer_id}/skip-objects", json={"labels": ["clip_id_1_copy_0"]})
    async with session_factory() as s:
        (await s.get(Job, job_id)).status = JobStatus.COMPLETE
        await s.commit()
    objs = {o["label"]: o for o in (await client.get(f"/api/v1/printers/{printer_id}/plate-results")).json()["objects"]}
    assert objs["clip_id_1_copy_0"]["state"] == "failed" and objs["clip_id_1_copy_0"]["skipped"] is True
    assert objs["bracket_id_0_copy_0"]["state"] == "ok"


async def test_an_object_not_on_the_plate_is_refused_and_nothing_is_sent(client, printing, session_factory):
    printer_id, job_id, mock = printing
    r = await client.post(f"/api/v1/printers/{printer_id}/skip-objects", json={"labels": ["bracket_id_0_copy_0", "nope"]})
    assert r.status_code == 422 and "nope" in r.json()["detail"]
    assert mock._skipped == set() and await _skipped(session_factory, job_id) is None


async def test_a_rejected_command_records_nothing(client, printing, session_factory):
    printer_id, job_id, mock = printing
    mock.skip_objects = lambda labels: False                               # type: ignore[method-assign]
    r = await client.post(f"/api/v1/printers/{printer_id}/skip-objects", json={"labels": ["clip_id_1_copy_0"]})
    assert r.status_code == 502
    assert await _skipped(session_factory, job_id) is None


async def test_unsupported_printer_gets_409_and_is_never_called(client, printing):
    printer_id, _, _ = printing
    other = MagicMock()
    other.connected = True
    other.get_capabilities.return_value = PrinterCapabilities(skip_objects=False)
    printer_manager._clients[printer_id] = other
    assert (await client.get(f"/api/v1/printers/{printer_id}/print-objects")).status_code == 409
    r = await client.post(f"/api/v1/printers/{printer_id}/skip-objects", json={"labels": ["clip_id_1_copy_0"]})
    assert r.status_code == 409
    other.skip_objects.assert_not_called()


async def test_no_active_print_with_a_map_means_nothing_to_skip(client, printing, session_factory):
    printer_id, job_id, _ = printing
    async with session_factory() as s:
        (await s.get(Job, job_id)).plate_objects = None
        await s.commit()
    assert (await client.get(f"/api/v1/printers/{printer_id}/print-objects")).json() == {"job_id": None, "bed": None, "objects": []}
    assert (await client.post(f"/api/v1/printers/{printer_id}/skip-objects", json={"labels": ["x"]})).status_code == 409


async def test_a_printer_that_has_finished_reports_no_active_print(client, printing, session_factory):
    printer_id, job_id, mock = printing
    mock.stop_print()
    r = await client.post(f"/api/v1/printers/{printer_id}/skip-objects", json={"labels": ["clip_id_1_copy_0"]})
    assert r.status_code == 409 and "active print" in r.json()["detail"]
    assert mock._skipped == set()                                            # nothing was sent
    assert await _skipped(session_factory, job_id) is None                   # nothing was recorded


async def test_a_send_that_fails_part_way_still_records_what_the_printer_skipped(client, printing, session_factory):
    """The first EXCLUDE_OBJECT lands, the second is refused: the first is really skipped, so closeout must see it."""
    printer_id, job_id, mock = printing

    def first_only(labels):
        mock._skipped.add(labels[0])
        return False
    mock.skip_objects = first_only
    r = await client.post(f"/api/v1/printers/{printer_id}/skip-objects",
                          json={"labels": ["bracket_id_0_copy_0", "clip_id_1_copy_0"]})
    assert r.status_code == 502 and "clip_id_1_copy_0" in r.json()["detail"] and "bracket_id_0_copy_0" not in r.json()["detail"]
    assert await _skipped(session_factory, job_id) == ["bracket_id_0_copy_0"]


async def test_an_object_skipped_at_the_printer_is_recorded_with_the_next_skip(client, printing, session_factory):
    printer_id, job_id, mock = printing
    mock._skipped.add("clip_id_1_copy_0")                                    # skipped from the printer's own screen
    r = await client.post(f"/api/v1/printers/{printer_id}/skip-objects", json={"labels": ["bracket_id_0_copy_0"]})
    assert r.status_code == 200, r.text
    assert await _skipped(session_factory, job_id) == ["bracket_id_0_copy_0", "clip_id_1_copy_0"]
