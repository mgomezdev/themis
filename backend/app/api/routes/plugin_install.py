"""Plugin installation API (BIZ-223, spec §3.11) and the admin restart. Admin interactive session only (API keys are
refused); every install/upgrade/rollback/uninstall/restart is audit-logged. Nothing takes effect until the admin restarts."""
from __future__ import annotations

import asyncio
import logging
import os
import signal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import require_admin_session
from ...database import get_session
from ...models import ApiKey, InstalledPlugin, Job, Printer
from ...plugins import PluginError, get_plugin
from ...plugins import installer, migrations as plugin_migrations
from ...plugins.host import plugin_host
from ...services import audit
from .plugins import install_info
from ..schemas.plugins import (
    InstallPreviewOut, InstallResultOut, RestartingOut, RestartStatusOut, UpdateCheckOut,
)
from ...enums import JobStatus
from typing import Any
from collections.abc import AsyncIterator

logger = logging.getLogger("app")
router = APIRouter(prefix="/api/v1", tags=["plugin-install"])
_admin = Depends(require_admin_session("settings:write"))


def _fail(e: PluginError) -> HTTPException:
    return HTTPException(status_code=422 if not isinstance(e, installer.InstallError) else 400, detail=str(e))


async def _chunks(f: UploadFile) -> AsyncIterator[bytes]:
    while chunk := await f.read(64 * 1024):
        yield chunk


def _result(row: InstalledPlugin) -> dict:
    return {"id": row.plugin_id, "name": row.name, "version": row.version, "status": row.status,
            "install": install_info(row), "restart_required": True}


@router.post("/plugins/install", summary="Install a plugin from an uploaded .zip/.tar.gz/.tgz (preview=true stages only)",
             response_model=InstallPreviewOut | InstallResultOut)
async def install_upload(preview: bool = False, file: UploadFile = File(...), key: ApiKey | None = _admin,
                         session: AsyncSession = Depends(get_session)) -> dict[str, dict[str, Any]] | dict[str, Any]:
    try:
        staged = await installer.stage_upload(_chunks(file), file.filename or "upload")
        if preview:
            return {"preview": staged.preview()}
        return _result(await installer.commit(session, staged.token, actor=audit.actor_of(key)))
    except PluginError as e:
        raise _fail(e)


class GithubBody(BaseModel):
    repo_url: str
    ref: str | None = None
    subdir: str | None = None
    preview: bool = False


@router.post("/plugins/install-from-github", summary="Install a plugin from a public GitHub repo (ref resolved to a commit)",
             response_model=InstallPreviewOut | InstallResultOut)
async def install_github(body: GithubBody, key: ApiKey | None = _admin, session: AsyncSession = Depends(get_session)) -> dict[str, dict[str, Any]] | dict[str, Any]:
    try:
        staged = await installer.stage_github(body.repo_url, body.ref or None, body.subdir or None)
        if body.preview:
            return {"preview": staged.preview()}
        return _result(await installer.commit(session, staged.token, actor=audit.actor_of(key)))
    except PluginError as e:
        raise _fail(e)


@router.post("/plugins/install/{token}/commit", summary="Commit a previewed (staged) install or upgrade",
             response_model=InstallResultOut)
async def commit_staged(token: str, key: ApiKey | None = _admin, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    try:
        return _result(await installer.commit(session, token, actor=audit.actor_of(key)))
    except PluginError as e:
        raise _fail(e)


@router.delete("/plugins/install/{token}", status_code=204, summary="Discard a previewed (staged) install",
               dependencies=[_admin])
async def discard_staged(token: str) -> None:
    try:
        installer.discard(token)
    except PluginError as e:
        raise _fail(e)


@router.get("/plugins/{plugin_id}/updates", summary="Check a GitHub-installed plugin for a newer commit",
            response_model=UpdateCheckOut, dependencies=[_admin])
async def check_updates(plugin_id: str, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    try:
        return await installer.check_update(await installer.get_row(session, plugin_id))
    except PluginError as e:
        raise _fail(e)


class UpgradeBody(BaseModel):
    preview: bool = False


@router.post("/plugins/{plugin_id}/upgrade", summary="Upgrade a GitHub-installed plugin to the latest commit of its ref",
             response_model=InstallPreviewOut | InstallResultOut)
async def upgrade(plugin_id: str, body: UpgradeBody | None = None, key: ApiKey | None = _admin,
                  session: AsyncSession = Depends(get_session)) -> dict[str, dict[str, Any]] | dict[str, Any]:
    body = body or UpgradeBody()
    try:
        row = await installer.get_row(session, plugin_id)
        if row.source != "github" or not row.source_url:
            raise installer.InstallError("only GitHub-installed plugins can be upgraded in place; upload the newer version")
        staged = await installer.stage_github(row.source_url, row.ref, row.subdir)
        if staged.toml.id != plugin_id:
            installer.discard(staged.token)
            raise installer.InstallError(f"the repository now provides plugin {staged.toml.id!r}, not {plugin_id!r}")
        if body.preview:
            return {"preview": staged.preview()}
        return _result(await installer.commit(session, staged.token, actor=audit.actor_of(key), expect_id=plugin_id))
    except PluginError as e:
        raise _fail(e)


@router.post("/plugins/{plugin_id}/rollback", summary="Go back to the previous version at the next restart",
             response_model=InstallResultOut)
async def rollback(plugin_id: str, key: ApiKey | None = _admin, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    try:
        return _result(await installer.rollback(session, plugin_id, actor=audit.actor_of(key)))
    except PluginError as e:
        raise _fail(e)


async def _remove_data(session: AsyncSession, plugin_id: str) -> None:
    """Drop the plugin's own tables (its migrations' down(), newest first), its settings row and its provider slot — on the
    caller's session and WITHOUT committing, so it lands in one transaction with the uninstall mark and its audit row."""
    from ...models import CapabilitySelection, PluginConfig
    manifest = get_plugin(plugin_id)
    if manifest is None:
        raise installer.InstallError("this plugin is not loaded, so its data cannot be removed (its migrations are not "
                                     "available); uninstall it and keep the data, or fix the plugin so it loads first")
    conn = await session.connection()
    while await plugin_migrations.rollback_plugin_migration(conn, manifest) is not None:
        pass
    cfg = await session.get(PluginConfig, plugin_id)
    if cfg is not None:
        await session.delete(cfg)
    await session.execute(delete(CapabilitySelection).where(CapabilitySelection.plugin_id == plugin_id))      # auto-select may reconsider later


async def _restore_enabled(plugin_id: str, was_enabled: bool) -> None:
    """A refused uninstall stops the plugin before it fails; put it back so "nothing was changed" is true."""
    if was_enabled and get_plugin(plugin_id) is not None and not plugin_host.is_enabled(plugin_id):
        try:
            await plugin_host.update_config(plugin_id, enabled=True)
        except Exception:
            logger.exception("Could not re-enable plugin %s after a failed uninstall", plugin_id)


@router.delete("/plugins/{plugin_id}", summary="Uninstall at the next restart (data is kept unless remove_data=true)",
               response_model=InstallResultOut)
async def uninstall(plugin_id: str, remove_data: bool = False, key: ApiKey | None = _admin,
                    session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    if get_plugin(plugin_id) is not None and await session.get(InstalledPlugin, plugin_id) is None:
        raise HTTPException(status_code=409, detail="Bundled plugins can be disabled, not uninstalled")
    was_enabled = plugin_host.is_enabled(plugin_id)
    try:
        await installer.get_row(session, plugin_id)
        if remove_data and get_plugin(plugin_id) is None:
            raise installer.InstallError("this plugin is not loaded, so its data cannot be removed (its migrations are not "
                                         "available); uninstall it and keep the data, or fix the plugin so it loads first")
        if get_plugin(plugin_id) is not None:
            await plugin_host.update_config(plugin_id, enabled=False)      # stop it now; the code goes at the restart
        if remove_data:
            await _remove_data(session, plugin_id)
        result = _result(await installer.mark_uninstall(session, plugin_id, actor=audit.actor_of(key), removed_data=remove_data))
    except PluginError as e:
        await session.rollback()
        await _restore_enabled(plugin_id, was_enabled)
        raise _fail(e)
    except Exception:
        await session.rollback()
        await _restore_enabled(plugin_id, was_enabled)
        logger.exception("Uninstalling plugin %s failed", plugin_id)
        raise HTTPException(status_code=500, detail="Uninstall failed; nothing was changed")
    if remove_data:
        await plugin_host.reload()
    return result


# --- restart ---------------------------------------------------------------------------------------------------------

def exit_process() -> None:                      # tests replace this: it ends the process (Docker's restart policy revives it)
    os.kill(os.getpid(), signal.SIGTERM)


async def _printing(session: AsyncSession) -> list[str]:
    rows = (await session.execute(select(Printer.name).join(Job, Job.assigned_printer_id == Printer.id)
                                  .where(Job.status == JobStatus.PRINTING))).scalars().all()
    return sorted(set(rows))


@router.get("/system/restart", summary="What a restart would apply, and whether anything is printing", dependencies=[_admin],
            response_model=RestartStatusOut)
async def restart_status(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    pending = (await session.execute(select(InstalledPlugin).where(
        InstalledPlugin.status.in_(("pending_restart", "pending_removal"))))).scalars().all()
    return {"pending": [{"plugin_id": r.plugin_id, "version": r.version, "status": r.status} for r in pending],
            "printing": await _printing(session)}


class RestartBody(BaseModel):
    force: bool = False


@router.post("/system/restart", summary="Restart Themis (applies every pending plugin change); warns if printing",
             response_model=RestartingOut)
async def restart(body: RestartBody | None = None, key: ApiKey | None = _admin, session: AsyncSession = Depends(get_session)) -> dict[str, bool]:
    printing = await _printing(session)
    if printing and not (body and body.force):
        raise HTTPException(status_code=409, detail={"error": "printing", "printers": printing})
    await audit.record(session, audit.actor_of(key), "system.restart", None, {"printing": printing})
    await session.commit()
    asyncio.get_running_loop().call_later(0.5, exit_process)           # after this response is sent
    return {"restarting": True}
