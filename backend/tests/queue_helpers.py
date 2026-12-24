"""Queue-engine test helpers shared across modules: a mock PrinterManager, an inline slice queue, seeded jobs and outbox reads."""
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from app.models import Job, JobPrinterConfig, Printer, UploadedFile
from app.services.printer_manager import PrinterManager
from app.services.queue_engine import QueueEngine
from tests.fake_topology import declared_topology


def _make_mock_printer_manager(printer_ids_ready: list[int]) -> PrinterManager:
    mgr = MagicMock(spec=PrinterManager)
    mgr.get_all_printer_ids.return_value = printer_ids_ready
    mgr.is_printer_ready.side_effect = lambda pid: pid in printer_ids_ready
    mgr.is_awaiting_plate_clear.return_value = False
    mock_client = MagicMock()
    mock_client.file_upload_supported = False
    mock_client.start_print.return_value = True
    mgr.get_client.return_value = mock_client
    return mgr


def _install_fake_put(engine: QueueEngine) -> None:
    """Bypass the slice worker by running queued coroutines inline.

    Unit tests that call _process_queue() directly never call start(), so the
    _slice_worker_task is not running. Replacing _slice_queue.put with this
    inline executor avoids PytestUnraisableExceptionWarning from orphaned tasks.
    """
    async def fake_put(item):
        _, _seq, coro = item
        await coro

    engine._slice_queue.put = fake_put  # type: ignore[method-assign]


async def _seed_job(factory, printer_id: int, status: str = "queued") -> int:
    async with factory() as session:
        # Ensure the target printer exists (queue engine checks queue_on before claiming)
        if await session.get(Printer, printer_id) is None:
            session.add(Printer(topology=declared_topology(), configured=True,
                id=printer_id,
                name=f"Printer {printer_id}",
                printer_type="elegoo_centauri",
                connection_config={},
                machine_profile_override="Test Machine Preset",
            ))
            await session.flush()
        f = UploadedFile(
            original_filename="test.3mf",
            stored_path="/data/uploads/x/model.3mf",
            relative_path="test.3mf",
            plates=[],
            uploaded_at=datetime.now(timezone.utc).isoformat(),
        )
        session.add(f)
        await session.flush()
        j = Job(
            uploaded_file_id=f.id,
            plate_number=1,
            queue_position=1.0,
            status=status,
            created_at=datetime.now(timezone.utc).isoformat(),
            updated_at=datetime.now(timezone.utc).isoformat(),
        )
        session.add(j)
        await session.flush()
        c = JobPrinterConfig(
            job_id=j.id,
            printer_id=printer_id,
            print_profile="0.20mm",
            filament_profile="PLA",
        )
        session.add(c)
        await session.commit()
        return j.id


async def _seed_completing_job(db, grams=17.5):
    from unittest.mock import MagicMock
    from app.models import Job, GcodeFile
    from app.services.queue_engine import QueueEngine
    from app.services.slicer_service import SlicerService

    printer_id = 1
    job_id = await _seed_job(db, printer_id, status="printing")
    async with db() as session:
        printer = await session.get(Printer, printer_id)
        printer.loaded_filaments = [{"type": "PLA", "color": "", "filament_profile": "PLA",
                                      "spoolman_spool_id": 42}]
        job = await session.get(Job, job_id)
        job.assigned_printer_id = printer_id
        job.actual_filament_grams = grams
        session.add(GcodeFile(job_id=job_id, printer_id=printer_id, path="/fake.gcode"))
        await session.commit()
    slicer = MagicMock(spec=SlicerService)
    slicer._data_dir = Path(tempfile.mkdtemp())
    return QueueEngine(db, _make_mock_printer_manager([printer_id]), slicer), printer_id, job_id


async def _outbox_rows(db):
    from sqlalchemy import select
    from app.models import InventoryPendingWrite
    async with db() as session:
        return list((await session.execute(select(InventoryPendingWrite).order_by(InventoryPendingWrite.id))).scalars())


async def _snapshot(db, job_id, pre, ref="42", provider="spoolman"):
    from app.models import JobSpoolSnapshot
    async with db() as session:
        session.add(JobSpoolSnapshot(job_id=job_id, printer_id=1, provider=provider, spool_ref=ref, pre_weight_g=pre,
                                     source="live" if pre is not None else "missing", taken_at="2026-01-01T00:00:00+00:00"))
        await session.commit()
