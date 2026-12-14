"""BIZ-415 full backup / restore."""
from __future__ import annotations

from .common import ApiModel


class BackupManifestOut(ApiModel):
    format: int
    schema_version: int
    created_at: str
    include_library: bool
    include_credentials: bool
    max_file_mb: int
    files: int
    skipped: list[str]


class BackupFileOut(ApiModel):
    name: str
    size: int
    created_at: str
    holds_credentials: bool          # made by an older Themis with credentials in plain text: delete it


class BackupConfigOut(ApiModel):
    enabled: bool
    interval_hours: int
    keep: int
    folder: str | None               # None = <data dir>/backups
    effective_folder: str
    include_library: bool
    max_file_mb: int
    last_run_at: str | None
    last_error: str | None


class BackupsOut(BackupConfigOut):
    backups: list[BackupFileOut]
    pending_restore: BackupManifestOut | None


class RestoreStagedOut(ApiModel):
    manifest: BackupManifestOut
    restart_required: bool
