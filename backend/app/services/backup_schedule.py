"""Scheduled full backups (BIZ-415): every `interval_hours`, a full backup into the configured folder (default
<data dir>/backups), keeping the newest `keep`. Checked every few minutes by a background task started at startup; the
archive is written in a worker thread, never on the event loop."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..models import BackupConfig
from . import full_backup

logger = logging.getLogger("app")
CHECK_SECONDS = 300.0
_lock = asyncio.Lock()


async def config(session: AsyncSession) -> BackupConfig:
    row = await session.get(BackupConfig, 1)
    if row is None:
        row = BackupConfig(id=1)
        session.add(row)
        await session.flush()
    return row


def folder_of(cfg: BackupConfig, data_dir: Path) -> Path:
    return Path(cfg.folder) if cfg.folder else data_dir / full_backup.BACKUP_DIR


def due(cfg: BackupConfig, now: datetime) -> bool:
    if not cfg.enabled:
        return False
    if not cfg.last_run_at:
        return True
    try:
        last = datetime.fromisoformat(cfg.last_run_at)
    except ValueError:
        return True
    return now - last >= timedelta(hours=max(1, cfg.interval_hours))


async def run_backup(factory: async_sessionmaker[AsyncSession], *, db_path: Path, data_dir: Path,
                     library_dir: Path) -> full_backup.Manifest:
    """One backup into the configured folder, then prune. Records the run (and any error) on the config row."""
    async with _lock:
        async with factory() as session:
            cfg = await config(session)
            folder = folder_of(cfg, data_dir)
            opts = full_backup.BackupOptions(cfg.include_library, cfg.include_credentials, cfg.max_file_mb)
            keep = cfg.keep
            await session.commit()
        started = datetime.now(timezone.utc)
        try:
            manifest = await asyncio.to_thread(full_backup.create_archive, folder / full_backup.archive_name(started), opts,
                                               db_path=db_path, data_dir=data_dir, library_dir=library_dir)
            await asyncio.to_thread(full_backup.prune, folder, keep)
            error = None
        except Exception as exc:
            logger.exception("Scheduled backup failed")
            manifest, error = None, f"{type(exc).__name__}: {exc}"[:1000]
        async with factory() as session:
            cfg = await config(session)
            cfg.last_run_at, cfg.last_error = started.isoformat(), error
            await session.commit()
        if manifest is None:
            raise RuntimeError(error or "backup failed")
        return manifest


async def loop(factory: async_sessionmaker[AsyncSession], *, db_path: Path, data_dir: Path, library_dir: Path) -> None:
    while True:
        try:
            async with factory() as session:
                cfg = await config(session)
                go = due(cfg, datetime.now(timezone.utc))
                await session.commit()
            if go:
                await run_backup(factory, db_path=db_path, data_dir=data_dir, library_dir=library_dir)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Backup schedule check failed")
        await asyncio.sleep(CHECK_SECONDS)
