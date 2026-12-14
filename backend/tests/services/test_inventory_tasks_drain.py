"""`inventory.tasks.drain` must not spin on tasks left behind by an earlier event loop.

pytest-asyncio gives each test its own loop. A task that finishes just as its loop closes never gets its `discard` callback run,
so it stays in the module-level `_tasks` set although done; a later test's `drain()` then looped forever at 100% CPU (the CI
backend job hit its 15-minute limit with this frame on top of the stack)."""
import asyncio
import threading

import pytest

from app.services.inventory import tasks


@pytest.fixture(autouse=True)
def _isolate_tasks():
    saved = set(tasks._tasks)
    tasks._tasks.clear()
    yield
    tasks._tasks.clear()
    tasks._tasks.update(saved)


async def _quick():
    return 1


async def _forever():
    await asyncio.sleep(3600)


def _leave_task_on_a_closed_loop(coro_fn):
    """Spawn on a fresh loop and close the loop before it runs the task's done callbacks."""
    loop = asyncio.new_event_loop()

    async def spawn_and_return():
        tasks.spawn(coro_fn())

    loop.run_until_complete(spawn_and_return())
    loop.close()


def _drain_in_thread(timeout: float = 5.0) -> str:
    """Run `drain()` on its own loop in a thread, so a busy-spinning drain fails the test instead of hanging it."""
    result: list[str] = []
    t = threading.Thread(target=lambda: result.append(asyncio.run(tasks.drain()) or "returned"), daemon=True)
    t.start()
    t.join(timeout)
    return result[0] if result else "hung"


def test_drain_skips_a_finished_task_whose_loop_closed_before_its_callbacks_ran():
    _leave_task_on_a_closed_loop(_quick)
    assert [t.done() for t in tasks._tasks] == [True]       # the leftover the hang came from
    assert _drain_in_thread() == "returned"
    assert not tasks._tasks


def test_drain_drops_a_pending_task_from_another_loop():
    _leave_task_on_a_closed_loop(_forever)
    assert [t.done() for t in tasks._tasks] == [False]
    assert _drain_in_thread() == "returned"
    assert not tasks._tasks


async def test_drain_still_waits_for_tasks_on_its_own_loop():
    done = []

    async def work():
        await asyncio.sleep(0.01)
        done.append(1)

    tasks.spawn(work())
    await tasks.drain()
    assert done == [1]
