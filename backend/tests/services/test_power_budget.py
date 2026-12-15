"""BIZ-412: staggered starts under a power budget."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.models import GcodeFile, Job, JobPrinterConfig, Printer, QueueConfig, UploadedFile
from app.services import power_budget as pb
from app.services.abstract_printer_client import PrinterCapabilities
from app.services.printer_manager import PrinterManager
from app.services.queue_engine import QueueEngine
from tests.fake_topology import declared_topology


def _p(circuit=None, watts=None):
    return SimpleNamespace(power_circuit=circuit, heat_watts=watts)


def test_off_by_default_lets_every_start_through():
    printers = {i: _p() for i in range(1, 6)}
    assert all(pb.try_reserve(i, printers, pb.Budget()) for i in printers)
    assert pb.heating_ids() == []                       # nothing tracked while the budget is off


def test_printer_count_limit_per_circuit():
    printers = {1: _p(), 2: _p(), 3: _p("garage"), 4: _p("garage")}
    b = pb.Budget(max_printers=1)
    assert pb.try_reserve(1, printers, b)
    assert not pb.try_reserve(2, printers, b)           # same (default) circuit: waits
    assert pb.try_reserve(3, printers, b)               # its own circuit has room
    assert not pb.try_reserve(4, printers, b)
    pb.release(1)
    assert pb.try_reserve(2, printers, b)


def test_watts_limit_uses_estimates_and_the_default():
    printers = {1: _p(watts=1000), 2: _p(watts=600), 3: _p(watts=400), 4: _p()}
    b = pb.Budget(max_watts=1500)
    assert pb.try_reserve(1, printers, b)
    assert not pb.try_reserve(2, printers, b)           # 1000 + 600 > 1500
    assert pb.try_reserve(3, printers, b)               # 1000 + 400 fits
    assert not pb.try_reserve(4, printers, b)           # + the 350 W default > 1500


def test_a_lone_printer_over_the_watts_budget_still_starts():
    assert pb.try_reserve(1, {1: _p(watts=5000)}, pb.Budget(max_watts=1500))


def _h(sent=True, since=0.0):
    return pb._Heating(since=since, sent=sent)


@pytest.mark.parametrize("state, idle, now, done", [
    ({"temperatures": {"bed": 40, "bed_target": 60}}, False, 30, False),
    ({"temperatures": {"bed": 58, "bed_target": 60}}, False, 30, True),          # within tolerance of target
    ({"temperatures": {"bed": 20, "bed_target": 0}}, False, 30, False),          # no target yet
    ({"layer_num": 1}, False, 30, True),                                         # printing (Bambu has no bed target)
    ({"progress": 2.0}, False, 30, True),
    ({}, False, 15 * 60, True),                                                  # timeout
    ({}, True, 30, False),                                                       # idle right after the start: not yet
    ({}, True, 120, True),                                                       # still idle long after: start didn't take
    ({"progress": 100.0, "layer_num": 250}, True, 5, False),                     # the last print's stale 100%, still idle
    ({"temperatures": {"bed": 60, "bed_target": 60}}, True, 5, False),           # idle readings never end heat-up early
])
def test_heat_done(state, idle, now, done):
    assert pb.heat_done(state, idle=idle, h=_h(), now=now, timeout_s=15 * 60) is done


def test_a_slot_reserved_for_an_upload_is_not_timed_out_before_the_start():
    assert pb.heat_done({}, idle=True, h=_h(sent=False), now=10_000, timeout_s=60) is False


def test_refresh_frees_finished_heatups():
    printers = {1: _p(), 2: _p()}
    b = pb.Budget(max_printers=1, timeout_minutes=15)
    assert pb.try_reserve(1, printers, b)
    pb.started(1)
    client = Mock(is_idle=False)
    mgr = Mock()
    mgr.get_all_printer_ids.return_value = [1, 2]
    mgr.get_client.return_value = client
    mgr.get_normalized_state.return_value = {"temperatures": {"bed": 30, "bed_target": 60}}
    assert pb.refresh(mgr, b) is False and pb.heating_ids() == [1]
    mgr.get_normalized_state.return_value = {"temperatures": {"bed": 60, "bed_target": 60}}
    assert pb.refresh(mgr, b) is True and pb.heating_ids() == []


def test_release_unsent_keeps_a_started_slot():
    printers = {1: _p(), 2: _p()}
    b = pb.Budget(max_printers=2)
    pb.try_reserve(1, printers, b)
    pb.try_reserve(2, printers, b)
    pb.started(1)
    pb.release_unsent(1)
    pb.release_unsent(2)
    assert pb.heating_ids() == [1]


# --- the queue engine --------------------------------------------------------------------------------------------------------


def _client():
    c = Mock(connected=True, is_idle=True, file_upload_supported=True)
    c.serialize_state.side_effect = lambda _: {"state": "IDLE"}
    c.get_capabilities.return_value = PrinterCapabilities()
    c.start_print.return_value = True
    c.upload_file.return_value = True
    return c


async def _seed_two_sliced(factory, tmp_path, *, max_heating: int):
    async with factory() as s:
        s.add(QueueConfig(id=1, max_heating_printers=max_heating))
        f = UploadedFile(original_filename="a.3mf", stored_path="/x/a.3mf", plates=[], uploaded_at="t")
        s.add(f)
        await s.flush()
        job_ids = []
        for pid in (1, 2):
            s.add(Printer(topology=declared_topology(), id=pid, name=f"P{pid}", printer_type="bambu", connection_config={},
                          configured=True, awaiting_plate_clear=False))
            await s.flush()
            gcode = tmp_path / f"job{pid}.gcode"
            gcode.write_bytes(b"G28\n")
            j = Job(uploaded_file_id=f.id, plate_number=1, queue_position=float(pid), status="sliced",
                    created_at="t", updated_at="t")
            s.add(j)
            await s.flush()
            s.add(JobPrinterConfig(job_id=j.id, printer_id=pid, print_profile=""))
            s.add(GcodeFile(job_id=j.id, printer_id=pid, path=str(gcode)))
            job_ids.append(j.id)
        await s.commit()
    return job_ids


async def _engine(factory, tmp_path):
    manager = PrinterManager()
    manager.set_session_factory(factory)
    await manager.load_awaiting_plate_clear_from_db()
    await manager.load_configured_from_db()
    clients = {1: _client(), 2: _client()}
    for pid, c in clients.items():
        manager.register_client(pid, c)
    return QueueEngine(factory, manager, Mock(_data_dir=tmp_path)), clients


@pytest.mark.parametrize("max_heating, starts", [(0, 2), (1, 1), (2, 2)])
async def test_the_queue_starts_only_as_many_printers_as_the_budget_allows(session_factory, tmp_path, max_heating, starts):
    job_ids = await _seed_two_sliced(session_factory, tmp_path, max_heating=max_heating)
    engine, clients = await _engine(session_factory, tmp_path)
    try:
        await engine._process_queue()
        await asyncio.gather(*engine._job_tasks)
        assert sum(c.start_print.call_count for c in clients.values()) == starts
        async with session_factory() as s:
            statuses = [(await s.get(Job, j)).status for j in job_ids]
        assert statuses.count("printing") == starts
        if starts == 1:
            assert statuses == ["printing", "sliced"]
            assert pb.waiting_reason(job_ids[1]) == pb.WAITING_REASON
            assert pb.waiting_reason(job_ids[0]) is None
    finally:
        await engine.stop()


async def test_the_waiting_job_starts_once_the_first_bed_is_hot(session_factory, tmp_path):
    job_ids = await _seed_two_sliced(session_factory, tmp_path, max_heating=1)
    engine, clients = await _engine(session_factory, tmp_path)
    try:
        await engine._process_queue()
        await asyncio.gather(*engine._job_tasks)
        assert clients[2].start_print.call_count == 0
        clients[1].is_idle = False
        clients[1].serialize_state.side_effect = lambda _: {"state": "RUNNING",
                                                            "temperatures": {"bed": 60, "bed_target": 60}}
        await engine._process_queue()
        await asyncio.gather(*engine._job_tasks)
        assert clients[2].start_print.call_count == 1
        async with session_factory() as s:
            assert (await s.get(Job, job_ids[1])).status == "printing"
        assert pb.waiting_reason(job_ids[1]) is None
    finally:
        await engine.stop()


async def test_a_failed_upload_gives_the_slot_back(session_factory, tmp_path):
    await _seed_two_sliced(session_factory, tmp_path, max_heating=1)
    engine, clients = await _engine(session_factory, tmp_path)
    clients[1].upload_file.return_value = False
    try:
        await engine._process_queue()
        await asyncio.gather(*engine._job_tasks)
        assert pb.heating_ids() in ([], [2])            # printer 1's slot was released; printer 2 may have taken it
        assert 1 not in pb.heating_ids()
    finally:
        await engine.stop()
