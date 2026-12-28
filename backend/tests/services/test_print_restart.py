"""A restart mid-print: the job stays printing until the printer says otherwise, and what the printer measured still lands on it."""
import pytest

from app.models import Job
from app.plugins.snapmaker.client import SnapmakerExtendedClient
from app.services import job_details
from app.services.printer_manager import printer_manager
from tests.services.test_reported_filament_deduction import drain, start
from tests.virtual_printers import fake_moonraker as fm


def virtual(monkeypatch):
    server = fm.VirtualMoonraker(objects=fm.u1_objects(), files={"a.gcode": {"data": b";", "modified": 1.0}})
    fm.install(monkeypatch, server)
    return server


def client_of(server):
    return SnapmakerExtendedClient(ip_address=server.ip)


def at(server, total: float, printed: float, state: str = "printing") -> None:
    server.update(print_stats={"state": state, "total_duration": total, "print_duration": printed,
                               "filament_used": 10.0 if printed else 0.0})


def test_a_printer_is_not_idle_before_it_has_said_anything(monkeypatch):
    server = virtual(monkeypatch)
    client = client_of(server)
    client._ws = server
    server.client = None                                           # the socket is open, the first status not in yet
    client._on_ws_open(server)
    client.state.klippy_ready = True
    assert client.connected and not client.is_idle
    fm.connect(server, client)
    assert client.is_idle


@pytest.mark.parametrize("finished_while_down", [False, True])
async def test_the_real_time_survives_a_restart(session_factory, monkeypatch, finished_while_down):
    server = virtual(monkeypatch)
    before = fm.connect(server, client_of(server))
    live = {"client": before}
    engine, printer_id, job_id, _, _ = await start(session_factory)
    engine._mgr._clients = {printer_id: before}
    monkeypatch.setattr(printer_manager, "get_client", lambda pid: live["client"])
    assert before.start_print("a.gcode")
    server.start_print("a.gcode")
    at(server, 500.0, 0.0)
    at(server, 1000.0, 500.0)
    await engine._reconcile_printing_jobs()

    after = client_of(server)                                      # Themis restarted: a client that knows nothing
    server.client = None
    if finished_while_down:
        at(server, 9000.0, 3000.0, "complete")
    live["client"] = after
    engine._mgr._clients = {printer_id: after}
    engine._mgr.get_normalized_state = lambda pid: {"state": "FINISH"}
    await engine._reconcile_printing_jobs()                        # before the printer is reachable: nothing is decided
    fm.connect(server, after)
    if not finished_while_down:
        await engine._reconcile_printing_jobs()
        at(server, 9000.0, 3000.0, "complete")
    await engine._reconcile_printing_jobs()
    await drain(session_factory)
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert (job.status, job.printed_seconds) == ("complete", 3500)


async def test_a_new_attempt_forgets_the_last_tracking(session_factory):
    engine, printer_id, job_id, _, _ = await start(session_factory)
    async with session_factory() as session:
        await job_details.set_details(session, job_id, "core", {"print_tracking": {"file": "a.gcode", "warmup_s": 1.0}})
        await session.commit()
    assert await engine.mark_printing(job_id, printer_id, origin="core")
    async with session_factory() as session:
        got = await job_details.get_details_in(session, job_id, ["print_tracking"], origin="core")
        assert got["print_tracking"]["value"] is None


def test_a_shorter_run_of_the_same_file_is_not_taken_for_the_resumed_print(monkeypatch):
    server = virtual(monkeypatch)
    client = client_of(server)
    client.resume_print_tracking({"file": "a.gcode", "warmup_s": 500.0, "total_s": 1000.0})
    fm.connect(server, client)
    server.start_print("a.gcode")
    at(server, 300.0, 200.0, "complete")
    assert client.print_usage() is None
