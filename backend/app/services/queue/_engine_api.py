"""What a mixin may assume about `self`: the attributes `QueueEngine.__init__` sets and the methods that live in a sibling mixin
or in `queue_engine.py`. A type-checker-only declaration (the mixins are never used alone; see README.md). At runtime
`EngineContract` is an empty class, so nothing here is inherited or shadows a real method. Keep each signature identical to the
method it describes: pyright checks the real override against it.
"""
from __future__ import annotations
import asyncio
import itertools
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Coroutine
from ...ids import JobId, PrinterId

if TYPE_CHECKING:
    from ..abstract_printer_client import AbstractPrinterClient
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    from ...models import Job
    from ..printer_manager import PrinterManager
    from ..providers.contract import CancelToken
    from ..slicer_service import SlicerService
    from .. import slice_cache

    class EngineContract:
        _factory: async_sessionmaker[AsyncSession]
        _mgr: PrinterManager
        _slicer: SlicerService
        _broadcast_cb: Callable[..., Awaitable[Any]] | None
        _executor: ThreadPoolExecutor
        _slice_queue: asyncio.PriorityQueue[tuple[int, int, Coroutine[Any, Any, None]]]
        _slice_seq: itertools.count[int]
        _slice_cancels: dict[int, tuple[int, CancelToken]]
        start_sent: set[int]
        _estimate_tasks: set[asyncio.Task[None]]

        def _spawn(self, coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task[Any]: ...
        def wake(self) -> None: ...
        async def _pool_plate_dropped(self, job_id: JobId, printer_id: PrinterId | None = None) -> None: ...
        async def _block_job(self, session: AsyncSession, job: Job, reason: str, *, notify: bool = False, unmatched_filaments: dict[str, Any] | None = None) -> None: ...
        async def save_slice(
            self, job_id: JobId, printer_id: PrinterId, artifact_path: str, inputs: "slice_cache.CacheKeyInputs | None",
        ) -> None: ...
        async def _publish_job_event(self, name: str, job_id: JobId, printer_id: PrinterId | None, origin: str | None, payload: dict[str, Any], *, dedup: str) -> None: ...
        async def _fire_webhooks(self, job_id: JobId, event: str, event_id: str | None = None) -> None: ...
        async def _fire_notifications(
            self, job_id: JobId, event: str, printer_id: PrinterId | None = None, reason: str | None = None, event_id: str | None = None,
            origin: str | None = None,
        ) -> None: ...
        async def _broadcast_job(self, job_id: JobId | None) -> None: ...
        async def _has_pending_sliced_job(self, session: AsyncSession, printer_id: PrinterId) -> bool: ...
        async def _do_upload_and_print(
            self, job_id: JobId, printer_id: PrinterId, gcode_path: str, plate_number: int, filament_selection: dict[str, Any] | None
        ) -> None: ...
        async def _drop_gcode(self, session: AsyncSession, job_id: JobId, printer_id: PrinterId) -> list[str]: ...

        async def _track_print(self, job_id: JobId, client: AbstractPrinterClient) -> None: ...
        async def _handle_slice_failure(self, job_id: JobId, printer_id: PrinterId, error: str) -> None: ...
        async def _fail_job_post_slice(self, job_id: JobId, printer_id: PrinterId, reason: str | None = None) -> None: ...
else:
    class EngineContract:
        pass
