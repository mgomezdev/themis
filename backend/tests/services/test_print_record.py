"""BIZ-423 §1: the print record — what a job printed, frozen when it was sent to the printer."""
from sqlalchemy import select

from app.models import GcodeFile, Job, JobPrinterConfig, Printer, UploadedFile
from app.services import print_record, slice_cache
from tests.fake_providers import FakeInventoryProvider
from tests.inventory_helpers import spool, use_provider
from tests.services.test_queue_engine import _seed_completing_job
from tests.waiting import settle_events

LOADED = [
    {"slot": 0, "type": "PLA", "subtype": "silk", "color": "#C0C0C0", "filament_id": "GFA00", "name": "PLA Silk",
     "filament_profile": "Polymaker PLA Silk", "inventory": {"provider": "spoolman", "spool_ref": "11"}},
    {"slot": 1, "type": "PETG", "color": "", "filament_profile": ""},     # no colour reported, no profile, not in inventory
]
INPUTS = {"machine_preset": "Bambu Lab P1S 0.4 nozzle", "process_preset": "0.20mm Standard",
          "filament_presets": ["Polymaker PLA Silk", "Generic PETG"], "provider": "laminus"}


async def _start(factory, *, filename="widget.3mf", spools=None):
    engine, printer_id, job_id = await _seed_completing_job(factory)
    fake = FakeInventoryProvider(spools=spools if spools is not None else [
        spool("11", 640.0, name="PLA Silk Silver", material="PLA", vendor="Polymaker", lot="LOT-7")])
    await use_provider(fake)
    async with factory() as s:
        job = await s.get(Job, job_id)
        f = await s.get(UploadedFile, job.uploaded_file_id)
        f.original_filename, f.folder, f.content_hash = filename, "/Customers/Acme", "abc123"
        printer = await s.get(Printer, printer_id)
        printer.loaded_filaments = [dict(x) for x in LOADED]
        printer.current_orca_printer_profile = "Bambu Lab P1S 0.4 nozzle"
        gcode = (await s.execute(select(GcodeFile).where(GcodeFile.job_id == job_id))).scalar_one()
        gcode.slice_inputs = dict(INPUTS)
        gcode.slicer = {"provider": "laminus", "name": "OrcaSlicer", "version": "2.3.1"}
        config = (await s.execute(select(JobPrinterConfig).where(JobPrinterConfig.job_id == job_id))).scalar_one()
        config.slot_plan = [{"model_filament": 1, "slot": 0}, {"model_filament": 2, "slot": 1}]
        config.print_profile = "0.20mm Standard"
        await s.commit()
    assert await engine.mark_printing(job_id, printer_id, origin="core")
    await settle_events(factory)
    async with factory() as s:
        return printer_id, job_id, fake, (await s.get(Job, job_id)).print_record


async def test_record_holds_file_slice_printer_and_each_slot_with_its_spool(session_factory):
    printer_id, job_id, _, rec = await _start(session_factory)
    assert rec["record_version"] == 1 and rec["sent_at"] and rec["attempt_id"]
    assert rec["model_file"]["name"] == "widget.3mf" and rec["model_file"]["folder"] == "/Customers/Acme"
    assert rec["model_file"]["content_hash"] == "abc123" and rec["presliced"] is False
    assert rec["slicing"] == {
        "printer_profile": "Bambu Lab P1S 0.4 nozzle", "process_profile": "0.20mm Standard",
        "filament_profiles": ["Polymaker PLA Silk", "Generic PETG"],
        "slicer": {"provider": "laminus", "name": "OrcaSlicer", "version": "2.3.1"}, "saved_slice_id": None}
    assert rec["printer"] == {"id": printer_id, "name": f"Printer {printer_id}"}
    silk, petg = rec["filaments"]
    assert (silk["model_filament"], silk["slot"]) == (1, 0)
    assert silk["reported"] == {"type": "PLA", "subtype": "silk", "color": "#C0C0C0", "filament_id": "GFA00", "name": "PLA Silk"}
    assert silk["filament_profile"] == "Polymaker PLA Silk"
    assert silk["inventory"] == {"provider": "spoolman", "spool_ref": "11"}
    assert silk["spool"] == {"status": "recorded", "name": "Polymaker PLA Silk Silver", "brand": "Polymaker", "material": "PLA",
                             "subtype": None, "color": None, "lot": "LOT-7", "weight_before_g": 640.0}
    # Not reported / not linked: present and null (unknown), never left out.
    assert petg["reported"]["color"] is None and petg["reported"]["filament_id"] is None
    assert petg["inventory"] is None and petg["spool"] is None


async def test_record_keeps_the_original_values_after_file_printer_and_spool_change(client, session_factory):
    printer_id, job_id, fake, before = await _start(session_factory)
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        f = await s.get(UploadedFile, job.uploaded_file_id)
        f.original_filename, f.folder, f.content_hash, f.missing = "renamed.3mf", "/Elsewhere", "edited", True
        printer = await s.get(Printer, printer_id)
        printer.name, printer.current_orca_printer_profile = "Renamed", "Other 0.6 nozzle"
        printer.loaded_filaments = [{"slot": 0, "type": "ABS", "color": "#FF0000"}]
        await s.commit()
    fake.spools.clear()                                   # the spool was deleted in inventory
    await print_record.fill_spools(session_factory, job_id, before["attempt_id"])   # a redelivery must not rewrite anything
    await settle_events(session_factory)
    async with session_factory() as s:
        assert (await s.get(Job, job_id)).print_record == before
    detail = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert detail["print_record"]["model_file"]["name"] == "widget.3mf"
    assert detail["print_record"]["printer"]["name"] == f"Printer {printer_id}"
    assert detail["print_record"]["filaments"][0]["spool"]["lot"] == "LOT-7"


async def test_unreadable_spool_is_recorded_as_unknown_not_left_pending(session_factory):
    _, _, _, rec = await _start(session_factory, spools=[])
    assert rec["filaments"][0]["spool"]["status"] == "unknown"
    assert rec["filaments"][0]["spool"]["lot"] is None


async def test_presliced_gcode_has_no_slicing_section(session_factory):
    _, _, _, rec = await _start(session_factory, filename="plate.gcode.3mf")
    assert rec["presliced"] is True and rec["slicing"] is None
    assert rec["model_file"]["name"] == "plate.gcode.3mf"


async def test_a_record_that_cannot_be_built_never_blocks_the_print_start(session_factory, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("bad slot data")
    monkeypatch.setattr(print_record, "_filaments", boom)
    engine, printer_id, job_id = await _seed_completing_job(session_factory)
    assert await engine.mark_printing(job_id, printer_id, origin="core")
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        assert job.status == "printing" and job.print_record is None


class _Provider:
    def __init__(self, health):
        self._health = health

    def health(self, timeout=None):
        if isinstance(self._health, Exception):
            raise self._health
        return self._health


def test_slicer_identity_names_the_engine_and_its_version():
    got = slice_cache.slicer_identity(_Provider({"orcaslicer_version": "OrcaSlicer 2.3.1-beta", "orca_version": "2.3.1"}), "laminus")
    assert got == {"provider": "laminus", "name": "OrcaSlicer", "version": "2.3.1"}
    assert slice_cache.slicer_identity(_Provider(RuntimeError("down")), "laminus") == {"provider": "laminus", "name": None, "version": None}
    pinned = slice_cache.slicer_identity(_Provider({"orcaslicer_version": "OrcaSlicer 2.4.0"}), "laminus", "2.2.0")
    assert pinned["version"] == "2.2.0" and pinned["name"] == "OrcaSlicer"


async def test_a_retry_replaces_the_record_with_the_new_attempts(session_factory):
    """A job that is sent again (a retry) gets the record of what it printed this time, not the first attempt's."""
    from unittest.mock import MagicMock
    from app.enums import JobStatus
    from app.services.queue_engine import QueueEngine
    from app.services.slicer_service import SlicerService
    from tests.services.test_queue_engine import _make_mock_printer_manager
    printer_id, job_id, _, first = await _start(session_factory)
    async with session_factory() as s:
        job = await s.get(Job, job_id)
        job.status = JobStatus.UPLOADING
        (await s.get(UploadedFile, job.uploaded_file_id)).original_filename = "widget-v2.3mf"
        await s.commit()
    engine = QueueEngine(session_factory, _make_mock_printer_manager([printer_id]), MagicMock(spec=SlicerService))
    assert await engine.mark_printing(job_id, printer_id, origin="core")
    await settle_events(session_factory)
    async with session_factory() as s:
        second = (await s.get(Job, job_id)).print_record
    assert second["attempt_id"] != first["attempt_id"]
    assert second["model_file"]["name"] == "widget-v2.3mf"
    assert second["filaments"][0]["spool"]["status"] == "recorded"
