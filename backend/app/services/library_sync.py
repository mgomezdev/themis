"""Periodic, metadata-only catalog synchronization for active routed sources."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.dialects.sqlite import insert

from ..database import rows_affected
from ..models import LibraryCatalogSchedule
from ..plugins import providers_of
from ..plugins.capabilities.library_source import CAPABILITY
from .library_catalog import CatalogSyncBusy, CatalogSyncError, sync_catalog
from typing import Any
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from ..plugins.host import PluginHost

POLL_SECONDS = 60
DEFAULT_INTERVAL_MINUTES = 60
logger = logging.getLogger("app")
# Syncs running in this process. Not read from the DB lease: a file download holds the same lease, and a count (not a set)
# keeps a second, refused request from clearing the first one's mark.
_running: Counter[str] = Counter()


def is_syncing(provider: str) -> bool:
    return _running[provider] > 0


def interval_seconds(host: PluginHost, provider: str) -> int:
    minutes = host.settings(provider).get(
        "sync_interval_minutes", DEFAULT_INTERVAL_MINUTES
    )
    if (
        isinstance(minutes, bool)
        or not isinstance(minutes, int)
        or not 0 <= minutes <= 10080
    ):
        minutes = DEFAULT_INTERVAL_MINUTES
    return minutes * 60


async def _defer(factory: async_sessionmaker[AsyncSession], provider: str, due: float) -> None:
    async with factory() as session:
        await session.execute(
            insert(LibraryCatalogSchedule)
            .values(provider_plugin_id=provider, next_due_at=due)
            .on_conflict_do_update(
                index_elements=["provider_plugin_id"], set_={"next_due_at": due}
            )
        )
        await session.commit()


async def synchronize(factory: async_sessionmaker[AsyncSession], host: PluginHost, provider: str) -> dict[str, Any]:
    """One health-recording path for manual and scheduled sync; no source writes."""
    _running[provider] += 1
    try:
        return await _synchronize(factory, host, provider)
    finally:
        _running[provider] -= 1


async def _synchronize(factory: async_sessionmaker[AsyncSession], host: PluginHost, provider: str) -> dict[str, Any]:
    try:
        result = await sync_catalog(factory, host, provider)
    except CatalogSyncBusy:
        raise
    except CatalogSyncError as exc:
        message = host.redact(provider, str(exc))
        await host.record_state(provider, catalog_error=message)
        raise CatalogSyncError(message) from None
    await host.record_state(
        provider,
        catalog_error=None,
        catalog_synced_at=datetime.now(timezone.utc).isoformat(),
    )
    # A successful manual sync also postpones the next automatic sweep.
    await _defer(factory, provider, time.time() + interval_seconds(host, provider))
    return result


async def sync_due(factory: async_sessionmaker[AsyncSession], host: PluginHost, provider: str) -> bool:
    interval = interval_seconds(host, provider)
    if interval == 0 or host.active_for(CAPABILITY, provider) is None:
        return False
    now = time.time()
    claimed_due = now + interval
    async with factory() as session:
        await session.execute(
            insert(LibraryCatalogSchedule)
            .values(provider_plugin_id=provider, next_due_at=0)
            .on_conflict_do_nothing()
        )
        claim = await session.execute(
            update(LibraryCatalogSchedule)
            .where(
                LibraryCatalogSchedule.provider_plugin_id == provider,
                LibraryCatalogSchedule.next_due_at <= now,
            )
            .values(next_due_at=claimed_due)
        )
        await session.commit()
        if rows_affected(claim) != 1:
            return False
    try:
        await synchronize(factory, host, provider)
    except CatalogSyncBusy:
        # Another source operation owns its lease. Retry on the next poll, but
        # don't overwrite a later successful manual sync's due timestamp.
        async with factory() as session:
            await session.execute(
                update(LibraryCatalogSchedule)
                .where(
                    LibraryCatalogSchedule.provider_plugin_id == provider,
                    LibraryCatalogSchedule.next_due_at == claimed_due,
                )
                .values(next_due_at=now + POLL_SECONDS)
            )
            await session.commit()
        return False
    except CatalogSyncError:
        pass  # health already recorded; durable claim backs off even after failure/crash.
    return True


class LibrarySyncLoop:
    def __init__(self) -> None:
        self._task = None

    async def start(self, factory: async_sessionmaker[AsyncSession], host: PluginHost) -> None:
        if self._task is None:
            self._task = asyncio.create_task(
                self._loop(factory, host), name="library-catalog-sync"
            )

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run_source(self, factory: async_sessionmaker[AsyncSession], host: PluginHost, provider: str) -> None:
        try:
            await sync_due(factory, host, provider)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Library catalog scheduled sync failed for %s", provider)

    async def _loop(self, factory: async_sessionmaker[AsyncSession], host: PluginHost) -> None:
        workers = {}
        try:
            while True:
                # Each provider has its own retained task. A slow catalog cannot
                # hold up another source's poll, while DB claims coordinate processes.
                for manifest in providers_of(CAPABILITY):
                    task = workers.get(manifest.id)
                    if task is None or task.done():
                        workers[manifest.id] = asyncio.create_task(
                            self._run_source(factory, host, manifest.id),
                            name=f"library-sync-{manifest.id}",
                        )
                await asyncio.sleep(POLL_SECONDS)
        finally:
            for task in workers.values():
                task.cancel()
            await asyncio.gather(*workers.values(), return_exceptions=True)


library_sync_loop = LibrarySyncLoop()
