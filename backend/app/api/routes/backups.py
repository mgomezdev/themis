"""Full backup and restore (BIZ-415): download an archive, scheduled backups to a folder, and restore on the next start.
See services/full_backup.py for what an archive holds and how a restore is applied."""
from __future__ import annotations

import asyncio
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.background import BackgroundTask

from ... import config as app_config
from ...auth import require_admin_session, require_scope
from ...database import get_session
from ...models import ApiKey, BackupConfig
from ...services import backup_schedule, full_backup
from ..schemas.backups import BackupConfigOut, BackupManifestOut, BackupsOut, RestoreStagedOut

router = APIRouter(prefix="/api/v1/backups", tags=["backups"])
_admin = Depends(require_admin_session("settings:write"))
_MAX_RESTORE_BYTES = 64 * 1024 * 1024 * 1024


def data_dir() -> Path:
    return app_config.get_app_data_dir()


def library_dir() -> Path:
    return app_config.get_library_dir()


async def _db_path(session: AsyncSession) -> Path:
    """The database this request's session talks to (so a backup always copies the live database)."""
    return Path(str((await session.connection()).engine.url.database))


def _config_dict(cfg: BackupConfig) -> dict:
    return {"enabled": cfg.enabled, "interval_hours": cfg.interval_hours, "keep": cfg.keep, "folder": cfg.folder,
            "effective_folder": str(backup_schedule.folder_of(cfg, data_dir())), "include_library": cfg.include_library,
            "max_file_mb": cfg.max_file_mb, "last_run_at": cfg.last_run_at,
            "last_error": cfg.last_error}


@router.get("", summary="Backup settings, stored backups and any pending restore", response_model=BackupsOut,
            dependencies=[Depends(require_scope("settings:read"))])
async def list_backups(session: AsyncSession = Depends(get_session)) -> dict:
    cfg = await backup_schedule.config(session)
    await session.commit()
    folder = backup_schedule.folder_of(cfg, data_dir())
    def scan() -> tuple[list[dict], full_backup.Manifest | None]:   # filesystem: off the event loop
        found = [{"name": p.name, "size": p.stat().st_size,
                  "created_at": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(),
                  "holds_credentials": full_backup.holds_credentials(p)}
                 for p in full_backup.list_archives(folder)]
        return found, full_backup.pending_restore(data_dir())
    files, pending = await asyncio.to_thread(scan)
    return {**_config_dict(cfg), "backups": files, "pending_restore": full_backup.to_dict(pending) if pending else None}


class BackupConfigIn(BaseModel):
    model_config = ConfigDict(extra="forbid")        # e.g. the removed `include_credentials`: refused, not ignored

    enabled: bool | None = None
    interval_hours: int | None = Field(default=None, ge=1, le=24 * 30)
    keep: int | None = Field(default=None, ge=1, le=1000)
    folder: str | None = Field(default=None, max_length=1024)       # "" = the default folder
    include_library: bool | None = None
    max_file_mb: int | None = Field(default=None, ge=0, le=1_000_000)


@router.put("/config", summary="Update scheduled backups", response_model=BackupConfigOut)
async def update_backup_config(body: BackupConfigIn, _key: ApiKey | None = _admin,
                               session: AsyncSession = Depends(get_session)) -> dict:
    """Omitted fields are left unchanged. A folder must be an absolute path; "" goes back to `<data dir>/backups`.
    Signed-in admin only."""
    cfg = await backup_schedule.config(session)
    for name in ("enabled", "interval_hours", "keep", "include_library", "max_file_mb"):
        value = getattr(body, name)
        if value is not None:
            setattr(cfg, name, value)
    if body.folder is not None:
        folder = body.folder.strip()
        if folder and not Path(folder).is_absolute():
            raise HTTPException(422, "The backup folder must be an absolute path")
        cfg.folder = folder or None
    await session.commit()
    return _config_dict(cfg)


@router.post("/run", summary="Run a scheduled-style backup now", response_model=BackupManifestOut)
async def run_backup_now(_key: ApiKey | None = _admin, session: AsyncSession = Depends(get_session)) -> dict:
    """A backup into the configured folder with the configured options, then the oldest beyond `keep` are deleted.
    Signed-in admin only."""
    db_path = await _db_path(session)
    factory = async_sessionmaker(session.bind, class_=AsyncSession, expire_on_commit=False)
    try:
        manifest = await backup_schedule.run_backup(factory, db_path=db_path, data_dir=data_dir(), library_dir=library_dir())
    except Exception as exc:
        raise HTTPException(500, f"Backup failed: {exc}") from exc
    return full_backup.to_dict(manifest)


@router.get("/archive", summary="Download a full backup", response_class=FileResponse,
            responses={200: {"content": {"application/zip": {}}, "description": "The backup archive"}})
async def download_backup(include_library: bool = True,
                          max_file_mb: int = Query(0, ge=0, le=1_000_000), _key: ApiKey | None = _admin,
                          session: AsyncSession = Depends(get_session)) -> FileResponse:
    """The whole install as one .zip: database, plugin settings and data, and (unless `include_library=false`) the library
    files, leaving out any over `max_file_mb` (0 = none). Credentials are always left out: a backup never holds one in plain
    text. Signed-in admin only."""
    db_path = await _db_path(session)
    tmp = Path(tempfile.mkdtemp(prefix="themis-backup-"))
    name = full_backup.archive_name()
    try:
        await asyncio.to_thread(full_backup.create_archive, tmp / name,
                                full_backup.BackupOptions(include_library, max_file_mb),
                                db_path=db_path, data_dir=data_dir(), library_dir=library_dir())
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return FileResponse(tmp / name, media_type="application/zip", filename=name,
                        background=BackgroundTask(shutil.rmtree, tmp, ignore_errors=True))


@router.post("/restore", summary="Stage a backup to restore on the next start", response_model=RestoreStagedOut,
             responses={422: {"description": "Not a Themis backup, a newer schema, or a damaged database"}})
async def stage_restore(file: UploadFile = File(...), _key: ApiKey | None = _admin) -> dict:
    """Checks the archive (format, a schema no newer than this Themis, a sound database) and unpacks it. Nothing changes until
    Themis restarts: the current database is then moved to `<data dir>/pre-restore-<time>/`, the backup's goes in its place
    and is migrated to this version. Signed-in admin only."""
    tmp = Path(tempfile.mkdtemp(prefix="themis-restore-"))
    try:
        upload = tmp / "upload.zip"
        size = 0
        with open(upload, "wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > _MAX_RESTORE_BYTES:
                    raise HTTPException(413, "Backup too large")
                await asyncio.to_thread(out.write, chunk)
        try:
            manifest = await asyncio.to_thread(full_backup.stage_restore, upload, data_dir())
        except full_backup.BackupError as exc:
            raise HTTPException(422, str(exc)) from exc
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp, ignore_errors=True)
    return {"manifest": full_backup.to_dict(manifest), "restart_required": True}


@router.delete("/restore", summary="Cancel a staged restore", status_code=204)
async def cancel_restore(_key: ApiKey | None = _admin) -> None:
    """Idempotent: succeeds whether or not a restore was staged."""
    await asyncio.to_thread(full_backup.cancel_pending_restore, data_dir())
