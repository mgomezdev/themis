"""A real QueueEngine over a library with one indexed 3MF (fixture `env`) and a fake slicer, for the slice-save/reuse tests."""
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select

from app.models import Job, JobPrinterConfig, Printer, UploadedFile
from app.services import slice_cache
from app.services.queue_engine import QueueEngine
from app.services.slicer_service import SliceRequest
from tests.fake_topology import declared_topology
from tests.queue_helpers import _install_fake_put, _make_mock_printer_manager
from tests.waiting import settle_background_tasks, wait_until


MACHINE = "Test Machine Preset"


GCODE = b"; filament used [g] = 12.5\n; estimated printing time (normal mode) = 1h 2m 3s\nG28\n"


FINGERPRINT = slice_cache.SlicerFingerprint("presethash", "2.3.1")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@pytest.fixture
def env(tmp_path, monkeypatch):
    library = tmp_path / "library"
    (library / "Prints").mkdir(parents=True)
    (library / "Prints" / "Benchy.3mf").write_bytes(b"model-bytes")
    monkeypatch.setenv("THEMIS_LIBRARY_DIR", str(library))
    monkeypatch.setenv("THEMIS_DATA_DIR", str(tmp_path / "data"))
    with patch("app.services.slice_cache.current_fingerprint", return_value=FINGERPRINT):
        yield library


async def _seed(factory, *, save=True, name=None, content_hash="srchash", printer_type="elegoo_centauri",
                filament_type="PETG") -> int:    # the ask's base type (subtype any)
    async with factory() as s:
        if await s.get(Printer, 1) is None:
            s.add(Printer(topology=declared_topology([{"slot": 0, "type": "PETG", "color": "#000000",
                                             "filament_profile": "Generic PETG"}]), configured=True, id=1, name="P1", printer_type=printer_type, connection_config={},
                          machine_profile_override=MACHINE,
                          loaded_filaments=[{"slot": 0, "type": "PETG", "color": "#000000",
                                             "filament_profile": "Generic PETG"}]))
            await s.flush()
        f = (await s.execute(select(UploadedFile).where(UploadedFile.relative_path == "Prints/Benchy.3mf"))).scalar()
        if f is None:
            st = (Path(os.environ["THEMIS_LIBRARY_DIR"]) / "Prints" / "Benchy.3mf").stat()
            f = UploadedFile(original_filename="Benchy.3mf", relative_path="Prints/Benchy.3mf", folder="/Prints",
                             content_hash=content_hash, plates=[{"plate_number": 1}], uploaded_at=_now(),
                             size_bytes=st.st_size, mtime=st.st_mtime)   # indexed as it is on disk
            s.add(f)
            await s.flush()
        j = Job(uploaded_file_id=f.id, plate_number=1, queue_position=1.0, status="queued", eligibility_confirmed=True, created_at=_now(),
                updated_at=_now(), save_slice=save, save_slice_name=name)
        s.add(j)
        await s.flush()
        s.add(JobPrinterConfig(job_id=j.id, printer_id=1, print_profile="0.20mm Standard",
                               ask_type=filament_type, ask_subtype="any", ask_color="#000000"))
        await s.commit()
        return j.id


def _engine(factory, tmp_path, *, archive=False):
    mgr = _make_mock_printer_manager([1])
    slicer = MagicMock()
    slicer._data_dir = tmp_path / "data"

    def fake_slice(req: SliceRequest, *_):
        out = tmp_path / "data" / "gcode" / str(req.job_id)
        out.mkdir(parents=True, exist_ok=True)
        path = out / (f"{req.artifact_basename}.gcode.3mf" if req.output_kind.value == "gcode_3mf" else f"out_j{req.job_id}.gcode")
        if archive:
            import zipfile
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("Metadata/plate_1.gcode", GCODE)
        else:
            path.write_bytes(GCODE)
        return str(path)

    slicer.slice.side_effect = fake_slice
    qe = QueueEngine(factory, mgr, slicer)
    _install_fake_put(qe)
    return qe, mgr


async def _run_to_printing(qe, factory, job_id):
    await qe._process_queue()

    async def _printing():
        async with factory() as s:
            return (await s.get(Job, job_id)).status == "printing"
    await wait_until(_printing, what="job to start printing")
    await settle_background_tasks()
