"""A real QueueEngine over the test DB with a fake printer manager/slicer whose online printers change between cycles, plus
seeding helpers. Fixtures `world` and `engine` are imported by the modules that use them."""
import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.models import Job, JobPrinterConfig, Printer, UploadedFile
from app.services.printer_manager import PrinterManager
from app.services.queue_engine import QueueEngine
from tests.fake_topology import declared_topology


class World:
    """Which printers are online (and therefore ready) can change between engine cycles."""

    def __init__(self, tmp_path: Path) -> None:
        self.online: set[int] = set()
        gcode = tmp_path / "out.gcode"
        gcode.write_text("G28\n")
        self.slicer = MagicMock()
        self.slicer.slice.return_value = str(gcode)
        self.mgr = MagicMock(spec=PrinterManager)
        self.mgr._clients = {}  # reconcile looks clients up here; none registered = 'printing' jobs are left alone
        self.mgr.get_all_printer_ids.side_effect = lambda: sorted(self.online)
        self.mgr.is_printer_ready.side_effect = lambda pid: pid in self.online
        self.mgr.is_awaiting_plate_clear.return_value = False
        client = MagicMock()
        client.file_upload_supported = False
        client.start_print.return_value = True
        self.mgr.get_client.return_value = client
        self.client = client


@pytest.fixture
def world(tmp_path) -> World:
    return World(tmp_path)


@pytest.fixture
def engine(session_factory, world):
    qe = QueueEngine(session_factory, world.mgr, world.slicer)

    async def run_inline(item):  # slice queue worker isn't running in unit tests: run the slice in place
        _, _seq, coro = item
        await coro

    qe._slice_queue.put = run_inline  # type: ignore[method-assign]
    yield qe
    qe._executor.shutdown(wait=False)


async def cycle(qe: QueueEngine) -> None:
    """One queue pass, then wait for the slice/print tasks it spawned."""
    await qe._process_queue()
    tasks = [t for t in asyncio.all_tasks() if t.get_name().startswith("slice-")]
    if tasks:
        await asyncio.gather(*tasks)


async def seed(factory, printers: dict[int, dict], jobs: list[dict]) -> list[int]:
    """printers: {id: {"loaded": [...], "machine": "..."}}; jobs (in insertion order): {"position": float,
    "printers": [ids], "type": "any", "color": "any", "failed": {printer_id: "error"}}. Returns job ids."""
    async with factory() as s:
        for pid, spec in printers.items():
            s.add(Printer(topology=declared_topology(spec.get("loaded", [])), configured=True, id=pid, name=f"P{pid}", printer_type="elegoo_centauri", connection_config={},
                          machine_profile_override=spec.get("machine", f"Machine P{pid}"),
                          loaded_filaments=spec.get("loaded", [])))
        f = UploadedFile(original_filename="a.3mf", stored_path="/x/a.3mf", plates=[], uploaded_at="t")
        s.add(f)
        await s.flush()
        ids = []
        for spec in jobs:
            j = Job(uploaded_file_id=f.id, plate_number=1, queue_position=spec["position"], status="queued",
                    created_at="t", updated_at="t")
            s.add(j)
            await s.flush()
            for pid in spec["printers"]:
                failed = spec.get("failed", {}).get(pid)
                s.add(JobPrinterConfig(
                    job_id=j.id, printer_id=pid, print_profile="0.20mm", filament_profile="PLA",
                    ask_type=None if spec.get("type", "any") == "any" else spec["type"],
                    ask_subtype=None if spec.get("type", "any") == "any" else "any",
                    ask_color=None if spec.get("color", "any") == "any" else spec["color"],
                    slice_failed=failed is not None, slice_error=failed))
            ids.append(j.id)
        await s.commit()
        return ids


async def job_state(factory, job_id: int) -> Job:
    async with factory() as s:
        return await s.get(Job, job_id)
