"""A job's planned printer (BIZ-397): the queue gives the job only to it while it holds."""
from app.models import Job, Printer
from tests.services.test_queue_ordering import cycle, engine, job_state, seed, world  # noqa: F401 (fixtures)


import pytest


@pytest.fixture(autouse=True)
def _alive(world):
    world.mgr.is_dead.return_value = False          # a MagicMock would read as truthy: every printer dead


async def _plan(factory, job_id, printer_id):
    async with factory() as s:
        (await s.get(Job, job_id)).planned_printer_id = printer_id
        await s.commit()


async def test_another_printer_leaves_a_planned_job_to_its_printer(engine, world, session_factory):
    a, b = await seed(session_factory, {1: {}, 2: {}}, [{"position": 1.0, "printers": [1, 2]}, {"position": 2.0, "printers": [1, 2]}])
    await _plan(session_factory, a, 2)
    world.online = {1}                                        # only printer 1 is ready: it skips a, takes b
    await cycle(engine)
    assert (await job_state(session_factory, a)).status == "queued"
    assert (await job_state(session_factory, b)).assigned_printer_id == 1


async def test_a_plan_on_a_printer_switched_off_by_hand_no_longer_holds_the_job(engine, world, session_factory):
    (a,) = await seed(session_factory, {1: {}, 2: {}}, [{"position": 1.0, "printers": [1, 2]}])
    await _plan(session_factory, a, 2)
    async with session_factory() as s:
        (await s.get(Printer, 2)).queue_on = False
        await s.commit()
    world.online = {1}
    await cycle(engine)
    assert (await job_state(session_factory, a)).assigned_printer_id == 1


async def test_a_plan_on_an_ineligible_printer_no_longer_holds_the_job(engine, world, session_factory):
    (a,) = await seed(session_factory, {1: {}, 2: {}}, [{"position": 1.0, "printers": [1, 2], "failed": {2: "boom"}}])
    await _plan(session_factory, a, 2)
    world.online = {1}
    await cycle(engine)
    assert (await job_state(session_factory, a)).assigned_printer_id == 1


async def test_the_planned_printer_takes_the_job(engine, world, session_factory):
    a, b = await seed(session_factory, {1: {}, 2: {}}, [{"position": 1.0, "printers": [1, 2]}, {"position": 2.0, "printers": [1, 2]}])
    await _plan(session_factory, b, 2)
    world.online = {1, 2}
    await cycle(engine)
    assert ((await job_state(session_factory, a)).assigned_printer_id, (await job_state(session_factory, b)).assigned_printer_id) == (1, 2)


async def test_a_plan_on_a_dead_printer_no_longer_holds_the_job(engine, world, session_factory):
    (a,) = await seed(session_factory, {1: {}, 2: {}}, [{"position": 1.0, "printers": [1, 2]}])
    await _plan(session_factory, a, 2)
    world.mgr.is_dead.side_effect = lambda pid: pid == 2
    world.online = {1}
    await cycle(engine)
    assert (await job_state(session_factory, a)).assigned_printer_id == 1


async def test_an_off_schedule_printer_keeps_its_plan(engine, world, session_factory):
    a, b = await seed(session_factory, {1: {}, 2: {}}, [{"position": 1.0, "printers": [1, 2]}, {"position": 2.0, "printers": [1, 2]}])
    await _plan(session_factory, a, 2)
    async with session_factory() as s:
        p = await s.get(Printer, 2)
        p.schedule_id, p.queue_on, p.queue_paused_reason = 1, False, "Off schedule: Day"
        await s.commit()
    world.online = {1}
    await cycle(engine)
    assert (await job_state(session_factory, a)).status == "queued"
    assert (await job_state(session_factory, b)).assigned_printer_id == 1
