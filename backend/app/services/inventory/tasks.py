"""Tracked fire-and-forget tasks for inventory work that must stay off the queue loop's critical path (snapshots, outbox
flushes). `spawn` is the single entry point so tests can intercept it and `drain` can wait for everything to settle."""
from __future__ import annotations

import asyncio
import logging
from typing import Coroutine

logger = logging.getLogger("app")

_tasks: set[asyncio.Task] = set()


def spawn(coro: Coroutine, name: str | None = None) -> asyncio.Task:
    task = asyncio.create_task(_guard(coro), name=name)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


async def _guard(coro: Coroutine) -> None:
    try:
        await coro
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Inventory background task failed")


async def drain() -> None:
    """Wait for every spawned task (tests, shutdown).

    Only tasks still running on this loop are awaited. A task can finish just as its loop closes, before the loop runs its
    `discard` callback, so it stays in `_tasks` although done; one from a closed loop can never be awaited here. Without the
    pruning, `gather` over only-done tasks completes without yielding and this loop spins forever (a 100% CPU hang)."""
    loop = asyncio.get_running_loop()
    while True:
        _tasks.difference_update({t for t in _tasks if t.done() or t.get_loop() is not loop})
        if not _tasks:
            return
        await asyncio.gather(*list(_tasks), return_exceptions=True)
