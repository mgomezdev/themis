"""Full backup and restore of a Themis install (BIZ-415), beyond the fleet backup.

One zip archive:

* `manifest.json` — format, the schema version (latest migration) it was taken at, when, and what's in it.
* `db/themis.db` — the whole database (jobs, projects, customers, inventory, maintenance, settings, plugin settings and
  plugin-owned tables), copied with SQLite's online backup API, so it is consistent while Themis runs.
* `data/...` — the data directory: installed plugins, plugin data, uploads, sliced gcode, closeout files ... Rebuildable
  caches (`filecache`, estimate / verify scratch) and the backups themselves are left out.
* `library/...` — the file library (it can live outside the data directory).

Library files (`library/`, and the data directory's `uploads` and `gcode`) can be left out, or only the large ones.

Credentials are always left out (printer password fields, plugin secrets, provider API keys, webhook secrets, the e-mail
password): a backup never holds a credential in plain text, so the archive is safe to store anywhere, and each secret is
re-entered after a restore. Password and API-key hashes stay: they let nobody in, and sign-in keeps working. A manifest's
`include_credentials` is always false for an archive made now; it is kept so an older archive that held them says so.

Restore is two-step, so a running Themis never has its database swapped under it:

1. `stage_restore` checks the archive (format, a schema not newer than this Themis, a sound database) and unpacks it to
   `<data dir>/restore-pending/`.
2. On the next start, before the database is opened, `apply_pending_restore` moves the current database aside to
   `<data dir>/pre-restore-<time>/` and puts the archive's in place; the migrations that run next bring an older backup's
   schema up to date. Files are copied over what is there; nothing else is deleted.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from collections.abc import Iterator

logger = logging.getLogger("app")

FORMAT = 1
DB_NAME = "themis.db"
PENDING_DIR = "restore-pending"
MAX_FILES = 1_000_000               # a restore refuses an archive with more
MAX_MANIFEST_BYTES = 64 * 1024 * 1024   # it lists every file left out for its size, so a big library makes a long one
DISK_MARGIN_BYTES = 256 * 1024 * 1024  # left free on the data disk by an unpacked restore
BACKUP_DIR = "backups"
ARCHIVE_PREFIX = "themis-backup-"
# Rebuildable or transient: never archived.
_SKIP_TOP = {"filecache", "gcode_estimates", "gcode_verify", BACKUP_DIR, PENDING_DIR}
# The data directory's library-like folders: left out with the library.
_LIBRARY_TOP = {"uploads", "gcode"}
# `share_token`: a public project link works as an access credential.
_SECRET_COLUMNS = {"api_key", "secret", "token", "password", "access_token", "refresh_token", "share_token"}
# Column-name suffixes that hold a bearer secret: a chat webhook URL carries its token, a push topic is its own password
# (the legacy pre-v048 notification columns kept both after the move into plugin secrets).
_SECRET_SUFFIXES = ("_password", "_webhook_url", "_topic")
# Endpoint URLs (`url`, `*_url`) can carry a credential (userinfo, a token in the path or query): stored masked, as the API
# shows them. These hold plain links, not endpoints, and are kept as they are.
_PLAIN_URL_COLUMNS = {("project_links", "url"), ("printer_alarms", "help_url"), ("installed_plugins", "source_url"),
                      ("library_catalog_entries", "source_url")}


class BackupError(ValueError):
    """An archive that can't be restored: the message says why."""


@dataclass(frozen=True)
class BackupOptions:
    include_library: bool = True
    max_file_mb: int = 0                     # library files larger than this are left out (0 = keep all)


@dataclass
class Manifest:
    format: int
    schema_version: int
    created_at: str
    include_library: bool
    include_credentials: bool
    max_file_mb: int
    files: int = 0
    skipped: list[str] = field(default_factory=list[str])     # library files left out for size


def schema_version() -> int:
    from ..migrations.runner import _MIGRATIONS  # pyright: ignore[reportPrivateUsage]
    return max(m.version for m in _MIGRATIONS)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- credentials ------------------------------------------------------------------------------------------------------------


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def scrub_credentials(conn: sqlite3.Connection) -> None:
    """Leave every stored secret out of a database copy (the fleet backup's redaction, applied to the whole database)."""
    from .credential_redaction import redact_connection_config
    from .webhook_service import mask_url
    cols = _columns(conn, "printers")
    if "connection_config" in cols:
        plugin = "plugin_id" if "plugin_id" in cols else "NULL"
        for pid, plugin_id, ptype, raw in conn.execute(
                f"SELECT id, {plugin}, printer_type, connection_config FROM printers").fetchall():
            try:
                cfg = json.loads(raw) if raw else {}
            except ValueError:
                cfg = {}
            if not isinstance(cfg, dict):
                continue
            cleaned = redact_connection_config(cfg, plugin_id, ptype)
            if cleaned != cfg:
                conn.execute("UPDATE printers SET connection_config = ? WHERE id = ?", (json.dumps(cleaned), pid))
    # Every other stored secret, found by column name across all tables (a plugin's own table included): `secrets` maps
    # are emptied; API keys, secrets, tokens and passwords are cleared. Hashes (`password_hash`, `key_hash`) stay.
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    for table in tables:
        for _cid, column, _type, notnull, _default, _pk in conn.execute(f'PRAGMA table_info("{table}")').fetchall():
            if column == "secrets":
                conn.execute(f'UPDATE "{table}" SET "{column}" = ?', ("{}",))
            elif column in _SECRET_COLUMNS or column.endswith(_SECRET_SUFFIXES):
                conn.execute(f'UPDATE "{table}" SET "{column}" = ?', ("" if notnull else None,))
            elif (column == "url" or column.endswith("_url")) and (table, column) not in _PLAIN_URL_COLUMNS:
                for rowid, url in conn.execute(f'SELECT rowid, "{column}" FROM "{table}"').fetchall():
                    masked = mask_url(url) if isinstance(url, str) else url
                    if masked != url:
                        conn.execute(f'UPDATE "{table}" SET "{column}" = ? WHERE rowid = ?', (masked, rowid))
    conn.commit()


# --- create -----------------------------------------------------------------------------------------------------------------


def _copy_database(db_path: Path, dest: Path) -> None:
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")       # a single self-contained file in the archive
            scrub_credentials(dst)                          # never a credential in plain text
            dst.execute("VACUUM")                           # scrubbed values leave no trace in free pages
        finally:
            dst.close()
    finally:
        src.close()


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _walk(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            yield Path(dirpath) / name


def create_archive(dest: Path, opts: BackupOptions, *, db_path: Path, data_dir: Path, library_dir: Path) -> Manifest:
    """Write a full backup to `dest` (written to a temp name, then renamed: a half-written archive is never left as `dest`)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    manifest = Manifest(FORMAT, schema_version(), _now().isoformat(), opts.include_library, False, opts.max_file_mb)
    limit = opts.max_file_mb * 1024 * 1024
    library_inside = _inside(library_dir, data_dir)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".backup-") as tmp:
        db_copy = Path(tmp) / DB_NAME
        _copy_database(db_path, db_copy)
        partial = Path(tmp) / "archive.zip"
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            z.write(db_copy, f"db/{DB_NAME}")

            def own(path: Path) -> bool:
                """This backup's own output: other archives in its folder and its temp dir (the folder may hold data)."""
                return path.parent.resolve() == dest.parent.resolve() and path.name.startswith(ARCHIVE_PREFIX) \
                    and path.suffix == ".zip" or _inside(path, Path(tmp))

            def add(path: Path, arcname: str, library: bool) -> None:
                if library and not opts.include_library:
                    return
                if library and limit and path.stat().st_size > limit:
                    manifest.skipped.append(arcname)
                    return
                z.write(path, arcname)
                manifest.files += 1

            if data_dir.is_dir():
                for path in _walk(data_dir):
                    rel = path.relative_to(data_dir)
                    top = rel.parts[0]
                    if len(rel.parts) == 1 and top.startswith(DB_NAME):
                        continue                              # themis.db, -wal, -shm: the copy above
                    if top in _SKIP_TOP or top.startswith("pre-restore-") or own(path) \
                            or (library_inside and _inside(path, library_dir)):
                        continue
                    add(path, f"data/{rel.as_posix()}", top in _LIBRARY_TOP)
            if library_dir.is_dir():
                for path in _walk(library_dir):
                    if own(path):
                        continue
                    add(path, f"library/{path.relative_to(library_dir).as_posix()}", True)
            z.writestr("manifest.json", json.dumps(asdict(manifest), indent=2))
        os.replace(partial, dest)
    return manifest


def archive_name(at: datetime | None = None) -> str:
    return f"{ARCHIVE_PREFIX}{(at or _now()).strftime('%Y%m%d-%H%M%S')}.zip"


def list_archives(folder: Path) -> list[Path]:
    """The backups in `folder`, newest first."""
    if not folder.is_dir():
        return []
    return sorted((p for p in folder.glob(f"{ARCHIVE_PREFIX}*.zip") if p.is_file()), key=lambda p: p.name, reverse=True)


def prune(folder: Path, keep: int) -> list[Path]:
    """Delete all but the newest `keep` backups (keep < 1 keeps one). Returns the deleted paths."""
    gone = list_archives(folder)[max(1, keep):]
    for p in gone:
        p.unlink(missing_ok=True)
    return gone


# --- restore ----------------------------------------------------------------------------------------------------------------


def holds_credentials(archive: Path) -> bool:
    """An archive an older Themis made with credentials in plain text (an unreadable one counts as not)."""
    try:
        return read_manifest(archive).include_credentials
    except (BackupError, OSError):
        return False


def read_manifest(archive: Path) -> Manifest:
    try:
        with zipfile.ZipFile(archive) as z:
            if z.getinfo("manifest.json").file_size > MAX_MANIFEST_BYTES:
                raise BackupError("Not a Themis backup (the manifest is too large)")
            raw = json.loads(z.read("manifest.json"))
    except BackupError:
        raise
    except (zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise BackupError("Not a Themis backup (no readable manifest)") from exc
    try:
        return Manifest(**{k: raw[k] for k in Manifest.__dataclass_fields__ if k in raw})
    except TypeError as exc:
        raise BackupError("The backup's manifest is incomplete") from exc


def _safe_member(name: str) -> PurePosixPath:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0] not in {"db", "data", "library", "manifest.json"}:
        raise BackupError(f"The backup holds an unsafe path: {name!r}")
    if p.parts[0] == "data" and len(p.parts) > 1 and (
            p.parts[1].startswith(DB_NAME) or p.parts[1] in (PENDING_DIR, "backups") or p.parts[1].startswith("pre-restore-")):
        raise BackupError(f"The backup holds a file it must not restore: {name!r}")   # the live DB / restore bookkeeping
    return p


def _check_fits(infos: list[zipfile.ZipInfo], data_dir: Path) -> None:
    """Refuse an archive before unpacking it: too many files, a path twice, or more data than the disk has room for. A real
    backup can be very large, so the free space is the limit, not a fixed size. The declared sizes can be trusted for this:
    `zipfile` never hands out more of a member than its declared size."""
    if len(infos) > MAX_FILES:
        raise BackupError(f"The backup holds more than {MAX_FILES:,} files")
    if len({i.filename for i in infos}) != len(infos):
        raise BackupError("The backup holds the same path twice")
    need, free = sum(i.file_size for i in infos), shutil.disk_usage(data_dir).free - DISK_MARGIN_BYTES
    if need > free:
        raise BackupError(f"The backup unpacks to {need / 1e9:.1f} GB, more than the free space in the data folder")


def stage_restore(archive: Path, data_dir: Path) -> Manifest:
    """Check `archive` and unpack it for the next start. Replaces any restore already pending."""
    manifest = read_manifest(archive)
    if manifest.format != FORMAT:
        raise BackupError(f"Backup format {manifest.format} isn't supported (this Themis reads format {FORMAT})")
    current = schema_version()
    if manifest.schema_version > current:
        raise BackupError(f"The backup is from a newer Themis (schema v{manifest.schema_version}; this one is "
                          f"v{current}): upgrade Themis first")
    staging = data_dir / f".{PENDING_DIR}.tmp"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    root = staging.resolve()
    try:
        with zipfile.ZipFile(archive) as z:
            names = z.namelist()
            _check_fits(z.infolist(), data_dir)
            if f"db/{DB_NAME}" not in names:
                raise BackupError("The backup holds no database")
            for name in names:
                if name.endswith("/"):
                    continue
                rel = _safe_member(name)
                target = staging.joinpath(*rel.parts)
                if not target.resolve().is_relative_to(root):        # e.g. a backslash or drive letter, where those separate
                    raise BackupError(f"The backup holds an unsafe path: {name!r}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(name) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
        db = sqlite3.connect(f"file:{staging / 'db' / DB_NAME}?mode=ro", uri=True)
        try:
            ok = db.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.DatabaseError as exc:
            raise BackupError("The backup's database is damaged") from exc
        finally:
            db.close()
        if not ok or ok[0] != "ok":
            raise BackupError("The backup's database is damaged")
        pending = data_dir / PENDING_DIR
        shutil.rmtree(pending, ignore_errors=True)
        os.replace(staging, pending)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return manifest


def pending_restore(data_dir: Path) -> Manifest | None:
    path = data_dir / PENDING_DIR / "manifest.json"
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text())
        return Manifest(**{k: raw[k] for k in Manifest.__dataclass_fields__ if k in raw})
    except (ValueError, TypeError):
        return None


def cancel_pending_restore(data_dir: Path) -> bool:
    pending = data_dir / PENDING_DIR
    if not pending.exists():
        return False
    shutil.rmtree(pending, ignore_errors=True)
    return True


def apply_pending_restore(*, db_path: Path, data_dir: Path, library_dir: Path) -> bool:
    """At startup, before the database is opened: put a staged backup in place. True if one was applied.

    Files are copied first and the database is swapped in last, so a failed copy (disk full) leaves the current database
    and the staged backup untouched: the restore is retried at the next start. The staging folder goes only on success."""
    pending = data_dir / PENDING_DIR
    staged_db = pending / "db" / DB_NAME
    if not staged_db.is_file():
        return False
    for sub, target in (("data", data_dir), ("library", library_dir)):
        src = pending / sub
        if src.is_dir():
            shutil.copytree(src, target, dirs_exist_ok=True)
    aside = data_dir / f"pre-restore-{_now().strftime('%Y%m%d-%H%M%S')}"
    aside.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        current = db_path.with_name(db_path.name + suffix)
        if current.exists():
            shutil.move(str(current), str(aside / current.name))
    shutil.move(str(staged_db), str(db_path))
    shutil.rmtree(pending, ignore_errors=True)
    logger.warning("Restored a full backup; the previous database is in %s", aside)
    return True


def to_dict(manifest: Manifest) -> dict[str, Any]:
    return asdict(manifest)
