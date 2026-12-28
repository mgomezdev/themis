"""v108: a finished print records how long it really took (the printer's clock, pauses left out) beside the slicer's estimate."""
import pytest

from app.models import Job, Printer
from app.services import job_details
from app.services.abstract_printer_client import PrintUsage
from app.services.fleet_analytics import _Bucket
from app.services.job_costs import Rates, compute
from app.services.printer_manager import printer_manager
from app.api.routes.projects import _project_progress
from app.plugins.snapmaker.client import SnapmakerExtendedClient
from tests.services.test_reported_filament_deduction import drain, start
from tests.virtual_printers import fake_moonraker as fm


def printing(monkeypatch):
    server = fm.VirtualMoonraker(objects=fm.u1_objects(), files={n: {"data": b";", "modified": 1.0} for n in ("a.gcode", "b.gcode")})
    fm.install(monkeypatch, server)
    client = fm.connect(server, SnapmakerExtendedClient(ip_address=server.ip))
    assert client.start_print("a.gcode")
    server.start_print("a.gcode")
    return server, client


def at(server, total: float, printed: float, state: str = "printing") -> None:
    server.update(print_stats={"state": state, "total_duration": total, "print_duration": printed, "filament_used": 10.0 if printed else 0.0})


def test_pauses_are_left_out_and_warm_up_is_not(monkeypatch):
    server, client = printing(monkeypatch)
    at(server, 500.0, 0.0)                   # heating and calibration before the first line
    at(server, 501.0, 1.0)
    at(server, 1000.0, 500.0, "paused")
    at(server, 13000.0, 500.0)
    at(server, 15000.0, 2500.0, "complete")
    usage = client.print_usage()
    assert usage.duration_s == 15000.0 and usage.active_s == 3000.0


def test_a_pause_nobody_saw_is_still_left_out(monkeypatch):
    server, client = printing(monkeypatch)
    at(server, 500.0, 0.0)
    at(server, 501.0, 1.0)
    fm.connect(server, client)               # the link dropped and came back: a whole pause and resume went by unseen
    at(server, 9000.0, 1000.0, "complete")
    assert client.print_usage().active_s == 1500.0


@pytest.mark.parametrize("gap", ["paused", "disconnected"])
def test_no_time_is_recorded_when_the_warm_up_could_not_be_read(monkeypatch, gap):
    server, client = printing(monkeypatch)
    at(server, 100.0, 0.0)
    if gap == "paused":
        at(server, 200.0, 0.0, "paused")
    else:
        client._mark_disconnected()
        fm.connect(server, client)
    at(server, 9000.0, 1000.0, "complete")
    assert client.print_usage().active_s is None


def test_the_next_print_reads_its_own_warm_up(monkeypatch):
    server, client = printing(monkeypatch)
    at(server, 100.0, 0.0, "paused")
    at(server, 900.0, 0.0, "cancelled")
    assert client.start_print("b.gcode")
    server.start_print("b.gcode")
    at(server, 60.0, 0.0)
    at(server, 300.0, 240.0, "complete")
    assert client.print_usage().active_s == 300.0


class Reports:
    connected = True

    def __init__(self, active_s):
        self.active_s = active_s

    def print_usage(self):
        return PrintUsage(filament_mm=1000.0, duration_s=50000.0, active_s=self.active_s)


@pytest.mark.parametrize("measured, printed, counted", [(36521.4, 36521, 36521), (None, None, 33261)])
async def test_completion_keeps_the_estimate_and_records_the_real_time(session_factory, monkeypatch, measured, printed, counted):
    monkeypatch.setattr(printer_manager, "get_client", lambda pid: Reports(measured))
    engine, printer_id, job_id, _, _ = await start(session_factory)
    async with session_factory() as session:
        (await session.get(Job, job_id)).actual_seconds = 33261
        await session.commit()
    assert await engine.complete_job(job_id, printer_id, origin="core")
    await drain(session_factory)
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert (job.actual_seconds, job.printed_seconds) == (33261, printed)
        assert (await session.get(Printer, printer_id)).lifetime_print_seconds == counted
        assert _project_progress([job])["actual_seconds"] == counted
        assert compute([job], [], [], Rates(machine=3600.0))["machine"] == counted
        totals = _Bucket()
        totals.add(job)
        assert totals.seconds == counted
        details = await job_details.get_details_in(session, job_id, ["print_seconds"], origin="core")
        assert details["print_seconds"]["value"] == counted


async def test_a_new_attempt_starts_without_the_last_real_time(session_factory):
    engine, printer_id, job_id, _, _ = await start(session_factory)
    async with session_factory() as session:
        (await session.get(Job, job_id)).printed_seconds = 99
        await session.commit()
    assert await engine.mark_printing(job_id, printer_id, origin="core")
    async with session_factory() as session:
        assert (await session.get(Job, job_id)).printed_seconds is None
