"""BIZ-415: full backup and restore round-trips a seeded install — database (every table), plugin data, library files —
with credentials left out unless asked for, older backups migrated on restore, and bad archives refused."""
from __future__ import annotations

import json
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.migrations.runner import run_migrations
from app.models import (BackupConfig, Customer, Job, MaintenanceItem, NotificationConfig, PluginConfig, Printer, Project, ProjectLink,
                        SpoolmanConfig, UploadedFile, WebhookConfig, WebhookDestination)
from app.services import backup_schedule, full_backup
from tests.fake_topology import declared_topology


@pytest.fixture
def install(tmp_path):
    data = tmp_path / "data"
    library = data / "library"
    (library / "Job Uploads").mkdir(parents=True)
    (library / "Job Uploads" / "cube.3mf").write_bytes(b"3mf" * 10)
    (library / "big.stl").write_bytes(b"x" * (2 * 1024 * 1024))
    (data / "plugin-data" / "spoolman").mkdir(parents=True)
    (data / "plugin-data" / "spoolman" / "state.json").write_text('{"k": 1}')
    (data / "uploads").mkdir()
    (data / "uploads" / "legacy.3mf").write_bytes(b"old")
    (data / "filecache").mkdir()
    (data / "filecache" / "thumb.png").write_bytes(b"cache")         # rebuildable: never archived
    return data, library


async def _seed(session_factory):
    async with session_factory() as s:
        s.add(Printer(topology=declared_topology(), id=1, name="Atlas", printer_type="bambu",
                      connection_config={"ip_address": "192.0.2.5", "serial_number": "01P", "access_code": "12345678"}))
        f = UploadedFile(original_filename="cube.3mf", stored_path="Job Uploads/cube.3mf", plates=[], uploaded_at="t")
        s.add(f)
        await s.flush()
        s.add(Job(uploaded_file_id=f.id, plate_number=1, queue_position=1.0, status="queued", created_at="t", updated_at="t"))
        s.add(Customer(name="Ada", email="ada@example.com", password_hash="h", created_at="t"))
        s.add(Project(name="Gears", created_at="t", updated_at="t"))
        s.add(MaintenanceItem(name="Wash plate", scope="general", created_at="t", updated_at="t"))
        s.add(PluginConfig(plugin_id="spoolman", enabled=True, settings={"url": "http://spool"}, secrets={"token": "s3cret"}))
        s.add(SpoolmanConfig(id=1, api_key="spool-key"))
        s.add(WebhookConfig(id=1, url="http://hook", secret="hook-secret"))
        # pre-v048 notification columns: v048 copied them into plugin secrets but left them in place
        s.add(NotificationConfig(id=1, discord_webhook_url="https://chat.example/hooks/legacy-hook-token",
                                 ntfy_topic="legacy-topic-secret", email_password="legacy-mail-pw"))
        await s.commit()


def _db_of(session_factory) -> Path:
    return Path(str(session_factory.kw["bind"].url.database))


def _rows(db: Path, sql: str):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


async def _migrate(db: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
    try:
        async with engine.begin() as conn:
            await run_migrations(conn)
    finally:
        await engine.dispose()


async def _round_trip(tmp_path, session_factory, install, opts):
    data, library = install
    archive = tmp_path / "out" / full_backup.archive_name()
    manifest = full_backup.create_archive(archive, opts, db_path=_db_of(session_factory), data_dir=data, library_dir=library)
    fresh = tmp_path / "fresh"
    fresh_lib = fresh / "library"
    fresh.mkdir()
    full_backup.stage_restore(archive, fresh)
    assert full_backup.pending_restore(fresh) is not None
    fresh_db = fresh / "themis.db"
    assert full_backup.apply_pending_restore(db_path=fresh_db, data_dir=fresh, library_dir=fresh_lib)
    assert full_backup.pending_restore(fresh) is None
    await _migrate(fresh_db)
    return manifest, archive, fresh, fresh_lib, fresh_db


async def test_a_seeded_install_round_trips_without_credentials(tmp_path, session_factory, install):
    await _seed(session_factory)
    manifest, archive, fresh, fresh_lib, db = await _round_trip(tmp_path, session_factory, install, full_backup.BackupOptions())
    assert manifest.schema_version == full_backup.schema_version() and not manifest.include_credentials
    # every seeded area is back
    assert _rows(db, "SELECT name FROM printers") == [("Atlas",)]
    assert _rows(db, "SELECT status FROM jobs") == [("queued",)]
    assert _rows(db, "SELECT name FROM customers") == [("Ada",)]
    assert _rows(db, "SELECT name FROM projects") == [("Gears",)]
    assert _rows(db, "SELECT name FROM maintenance_items") == [("Wash plate",)]
    assert _rows(db, "SELECT settings FROM plugin_configs WHERE plugin_id='spoolman'") == [('{"url": "http://spool"}',)]
    # files: library, plugin data, uploads; caches are not archived
    assert (fresh_lib / "Job Uploads" / "cube.3mf").read_bytes() == b"3mf" * 10
    assert (fresh_lib / "big.stl").stat().st_size == 2 * 1024 * 1024
    assert json.loads((fresh / "plugin-data" / "spoolman" / "state.json").read_text()) == {"k": 1}
    assert (fresh / "uploads" / "legacy.3mf").read_bytes() == b"old"
    assert not (fresh / "filecache").exists()
    # credentials left out, everything else of the printer kept
    cfg = json.loads(_rows(db, "SELECT connection_config FROM printers")[0][0])
    assert cfg == {"ip_address": "192.0.2.5", "serial_number": "01P", "access_code": ""}
    assert _rows(db, "SELECT secrets FROM plugin_configs") == [("{}",)]
    assert _rows(db, "SELECT api_key FROM spoolman_config") == [(None,)]
    assert _rows(db, "SELECT url, secret FROM webhook_config") == [("http://hook", None)]
    raw = Path(archive).read_bytes()
    with zipfile.ZipFile(archive) as z:
        raw_db = z.read("db/themis.db")
    assert _rows(db, "SELECT discord_webhook_url, ntfy_topic, email_password FROM notification_config") == [(None, None, None)]
    for secret in (b"12345678", b"s3cret", b"spool-key", b"hook-secret", b"legacy-hook-token", b"legacy-topic-secret",
                   b"legacy-mail-pw"):
        assert secret not in raw_db and secret not in raw              # nowhere in the archive


def test_no_option_puts_credentials_in_a_backup():
    """Credentials never go into a backup in plain text: there is no option to ask for them."""
    assert set(full_backup.BackupOptions.__dataclass_fields__) == {"include_library", "max_file_mb"}


async def test_library_files_can_be_left_out_whole_or_over_a_size(tmp_path, session_factory, install):
    data, library = install
    m = full_backup.create_archive(tmp_path / "a.zip", full_backup.BackupOptions(max_file_mb=1), db_path=_db_of(session_factory),
                                   data_dir=data, library_dir=library)
    assert m.skipped == ["library/big.stl"]
    names = zipfile.ZipFile(tmp_path / "a.zip").namelist()
    assert "library/Job Uploads/cube.3mf" in names and "library/big.stl" not in names
    full_backup.create_archive(tmp_path / "b.zip", full_backup.BackupOptions(include_library=False),
                               db_path=_db_of(session_factory), data_dir=data, library_dir=library)
    names = zipfile.ZipFile(tmp_path / "b.zip").namelist()
    assert not any(n.startswith(("library/", "data/uploads/")) for n in names)
    assert "data/plugin-data/spoolman/state.json" in names and "db/themis.db" in names


async def test_an_older_backup_is_migrated_on_restore(tmp_path, install):
    data, library = install
    db = tmp_path / "old.db"
    await _migrate(db)                                    # a real migrated install ...
    engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
    async with async_sessionmaker(engine)() as s:
        s.add(Printer(name="Atlas", printer_type="bambu", connection_config={}))
        await s.commit()
    await engine.dispose()
    con = sqlite3.connect(db)                             # ... one migration behind, as an older Themis left it
    con.execute("DROP TABLE backup_config")
    con.execute("DELETE FROM schema_migrations WHERE version = 95")
    con.commit()
    con.close()
    archive = tmp_path / "old.zip"
    full_backup.create_archive(archive, full_backup.BackupOptions(), db_path=db, data_dir=data, library_dir=library)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    full_backup.stage_restore(archive, fresh)
    full_backup.apply_pending_restore(db_path=fresh / "themis.db", data_dir=fresh, library_dir=fresh / "library")
    assert _rows(fresh / "themis.db", "SELECT name FROM sqlite_master WHERE name='backup_config'") == []
    await _migrate(fresh / "themis.db")
    assert _rows(fresh / "themis.db", "SELECT name FROM sqlite_master WHERE name='backup_config'") == [("backup_config",)]
    assert _rows(fresh / "themis.db", "SELECT name FROM printers") == [("Atlas",)]


async def test_restore_moves_the_current_database_aside(tmp_path, session_factory, install):
    data, library = install
    archive = tmp_path / "a.zip"
    full_backup.create_archive(archive, full_backup.BackupOptions(), db_path=_db_of(session_factory), data_dir=data,
                               library_dir=library)
    target = tmp_path / "target"
    target.mkdir()
    (target / "themis.db").write_bytes(b"current")
    (target / "themis.db-wal").write_bytes(b"wal")
    full_backup.stage_restore(archive, target)
    full_backup.apply_pending_restore(db_path=target / "themis.db", data_dir=target, library_dir=target / "library")
    aside = next(target.glob("pre-restore-*"))
    assert (aside / "themis.db").read_bytes() == b"current" and (aside / "themis.db-wal").exists()
    assert not (target / "themis.db-wal").exists()


async def test_a_restore_whose_file_copy_fails_leaves_the_current_database_and_retries(tmp_path, session_factory, install,
                                                                                         monkeypatch):
    data, library = install
    archive = tmp_path / "a.zip"
    full_backup.create_archive(archive, full_backup.BackupOptions(), db_path=_db_of(session_factory), data_dir=data,
                               library_dir=library)
    target = tmp_path / "target"
    target.mkdir()
    (target / "themis.db").write_bytes(b"current")
    full_backup.stage_restore(archive, target)

    def disk_full(*_a, **_k):
        raise OSError(28, "No space left on device")
    real_copytree = full_backup.shutil.copytree
    monkeypatch.setattr(full_backup.shutil, "copytree", disk_full)
    with pytest.raises(OSError):
        full_backup.apply_pending_restore(db_path=target / "themis.db", data_dir=target, library_dir=target / "library")
    assert (target / "themis.db").read_bytes() == b"current"                 # untouched
    assert not list(target.glob("pre-restore-*"))
    assert full_backup.pending_restore(target) is not None                    # still staged: retried at the next start

    monkeypatch.setattr(full_backup.shutil, "copytree", real_copytree)
    assert full_backup.apply_pending_restore(db_path=target / "themis.db", data_dir=target, library_dir=target / "library")
    assert (target / "themis.db").read_bytes() != b"current"
    assert full_backup.pending_restore(target) is None


def _zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, body in entries.items():
            z.writestr(name, body)
    return path


def _manifest(**kw) -> bytes:
    base = dict(format=1, schema_version=1, created_at="t", include_library=True, include_credentials=False, max_file_mb=0)
    return json.dumps({**base, **kw}).encode()


@pytest.mark.parametrize("entries, message", [
    ({"x.txt": b"no"}, "Not a Themis backup"),
    ({"manifest.json": _manifest(schema_version=10_000)}, "newer Themis"),
    ({"manifest.json": _manifest(format=99)}, "format 99"),
    ({"manifest.json": _manifest()}, "no database"),
    ({"manifest.json": _manifest(), "db/themis.db": b"garbage" * 100}, "damaged"),
    ({"manifest.json": _manifest(), "db/themis.db": b"", "../evil": b"x"}, "unsafe path"),
    ({"manifest.json": _manifest(), "db/themis.db": b"", "data/themis.db": b"x"}, "must not restore"),
    ({"manifest.json": _manifest(), "db/themis.db": b"", "data/restore-pending/x": b"x"}, "must not restore"),
])
def test_bad_archives_are_refused_and_nothing_is_staged(tmp_path, entries, message):
    archive = _zip(tmp_path / "bad.zip", entries)
    with pytest.raises(full_backup.BackupError, match=message):
        full_backup.stage_restore(archive, tmp_path)
    assert full_backup.pending_restore(tmp_path) is None
    assert not (tmp_path / full_backup.PENDING_DIR).exists() and not list(tmp_path.glob(".restore-pending*"))


def test_prune_keeps_the_newest(tmp_path):
    for day in range(1, 6):
        (tmp_path / full_backup.archive_name(datetime(2026, 1, day, tzinfo=timezone.utc))).write_bytes(b"z")
    full_backup.prune(tmp_path, 2)
    assert [p.name for p in full_backup.list_archives(tmp_path)] == [
        "themis-backup-20260105-000000.zip", "themis-backup-20260104-000000.zip"]


def test_schedule_is_due_after_the_interval():
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    cfg = BackupConfig(enabled=True, interval_hours=24, last_run_at=None)
    assert backup_schedule.due(cfg, now)
    cfg.last_run_at = (now - timedelta(hours=23)).isoformat()
    assert not backup_schedule.due(cfg, now)
    cfg.last_run_at = (now - timedelta(hours=24)).isoformat()
    assert backup_schedule.due(cfg, now)
    cfg.enabled = False
    assert not backup_schedule.due(cfg, now)


async def test_a_scheduled_run_writes_prunes_and_records(tmp_path, session_factory, install, monkeypatch):
    data, library = install
    clock = [datetime.now(timezone.utc)]            # archive names have one-second resolution: step the clock between runs

    class _SteppedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]
    monkeypatch.setattr(backup_schedule, "datetime", _SteppedClock)
    async with session_factory() as s:
        s.add(BackupConfig(id=1, enabled=True, keep=2, include_library=False))
        await s.commit()
    for _ in range(3):
        await backup_schedule.run_backup(session_factory, db_path=_db_of(session_factory), data_dir=data, library_dir=library)
        clock[0] += timedelta(seconds=1)
    archives = full_backup.list_archives(data / "backups")
    assert len(archives) == 2
    async with session_factory() as s:
        cfg = await s.get(BackupConfig, 1)
        assert cfg.last_run_at is not None and cfg.last_error is None
    # the backups folder is never archived inside a backup
    assert not any(n.startswith("data/backups/") for n in zipfile.ZipFile(archives[0]).namelist())


def _archived_db(tmp_path: Path, archive: Path) -> Path:
    out = tmp_path / "archived.db"
    out.write_bytes(zipfile.ZipFile(archive).read("db/themis.db"))
    return out


async def test_leaks_the_column_scan_alone_missed_are_scrubbed(tmp_path, session_factory, install):
    """A printer whose plugin is gone fails closed; endpoint URLs are stored masked; a public share link is dropped.
    Plain links (a project's link) are kept as they are."""
    data, library = install
    async with session_factory() as s:
        s.add(Printer(topology=declared_topology(), id=7, name="Ghost", printer_type="gone_plugin", plugin_id="gone_plugin",
                      connection_config={"ip_address": "192.0.2.9", "access_code": "ghost-secret", "lan_key": "ghost-key"}))
        s.add(SpoolmanConfig(id=1, url="http://u:spool-pass@spool.lan/api"))
        s.add(WebhookDestination(name="ops", url="https://hooks.example/x?token=dest-token", events=[], created_at="t",
                                 updated_at="t"))
        project = Project(name="Gears", created_at="t", updated_at="t", share_token="share-secret")
        s.add(project)
        await s.flush()
        s.add(ProjectLink(project_id=project.id, label="docs", url="https://docs.example/page?id=7", created_at="t"))
        await s.commit()
    archive = tmp_path / full_backup.archive_name()
    full_backup.create_archive(archive, full_backup.BackupOptions(include_library=False), db_path=_db_of(session_factory),
                               data_dir=data, library_dir=library)
    db = _archived_db(tmp_path, archive)
    assert json.loads(_rows(db, "SELECT connection_config FROM printers WHERE id=7")[0][0]) == \
        {"ip_address": "192.0.2.9", "access_code": "", "lan_key": ""}
    assert _rows(db, "SELECT url FROM spoolman_config") == [("http://***@spool.lan/api",)]
    assert _rows(db, "SELECT url FROM webhook_destinations") == [("https://hooks.example/x?token=***",)]
    assert _rows(db, "SELECT share_token FROM projects") == [(None,)]
    assert _rows(db, "SELECT url FROM project_links") == [("https://docs.example/page?id=7",)]
    raw = archive.read_bytes() + zipfile.ZipFile(archive).read("db/themis.db")
    for secret in (b"ghost-secret", b"ghost-key", b"spool-pass", b"dest-token", b"share-secret"):
        assert secret not in raw


async def test_a_scheduled_backup_holds_no_credentials(tmp_path, session_factory, install):
    data, library = install
    await _seed(session_factory)
    async with session_factory() as s:
        s.add(BackupConfig(id=1, enabled=True, include_library=False))
        await s.commit()
    await backup_schedule.run_backup(session_factory, db_path=_db_of(session_factory), data_dir=data, library_dir=library)
    (archive,) = full_backup.list_archives(data / "backups")
    assert not full_backup.holds_credentials(archive)
    db = zipfile.ZipFile(archive).read("db/themis.db")
    for secret in (b"12345678", b"s3cret", b"spool-key", b"hook-secret"):
        assert secret not in db


def test_an_older_archive_with_credentials_is_flagged(tmp_path):
    def archive(name: str, include_credentials: bool) -> Path:
        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("manifest.json", json.dumps({"format": 1, "schema_version": 95, "created_at": "t",
                                                    "include_library": True, "include_credentials": include_credentials,
                                                    "max_file_mb": 0}))
        return path
    assert full_backup.holds_credentials(archive("old.zip", True))
    assert not full_backup.holds_credentials(archive("new.zip", False))
    (tmp_path / "junk.zip").write_bytes(b"not a zip")
    assert not full_backup.holds_credentials(tmp_path / "junk.zip")


# --- an archive that would not fit is refused before it is unpacked (third-party review, Jan 2027) ----------------------

def _good(**more: bytes) -> dict[str, bytes]:
    return {"manifest.json": _manifest(), "db/themis.db": b"x" * 1000, **more}


@pytest.mark.parametrize("limit, message", [("files", "more than 1 files"), ("disk", "free space"), ("manifest", "manifest is too large")])
def test_an_archive_over_a_limit_is_refused_before_anything_is_written(tmp_path, monkeypatch, limit, message):
    archive = _zip(tmp_path / "big.zip", _good())
    if limit == "files":
        monkeypatch.setattr(full_backup, "MAX_FILES", 1)
    elif limit == "manifest":
        monkeypatch.setattr(full_backup, "MAX_MANIFEST_BYTES", 10)
    else:
        free = full_backup.DISK_MARGIN_BYTES + 500
        monkeypatch.setattr(full_backup.shutil, "disk_usage", lambda _: type("Usage", (), {"free": free})())
    data = tmp_path / "data"
    data.mkdir()
    written = []
    monkeypatch.setattr(full_backup.shutil, "copyfileobj", lambda *a, **k: written.append(a))
    with pytest.raises(full_backup.BackupError, match=message):
        full_backup.stage_restore(archive, data)
    assert written == [] and full_backup.pending_restore(data) is None


def test_an_archive_with_one_path_twice_is_refused(tmp_path):
    archive = _zip(tmp_path / "twice.zip", _good())
    with zipfile.ZipFile(archive, "a") as z, pytest.warns(UserWarning, match="Duplicate"):
        z.writestr("db/themis.db", b"another")
    with pytest.raises(full_backup.BackupError, match="same path twice"):
        full_backup.stage_restore(archive, tmp_path)


async def test_a_backup_that_leaves_out_a_great_many_files_can_still_be_restored(tmp_path, session_factory, install, monkeypatch):
    """Its manifest names every file that was left out, which used to grow past what a restore accepts."""
    data, library = install
    names = [library / f"{'n' * 200}{i}.stl" for i in range(6000)]
    real = full_backup._walk
    monkeypatch.setattr(full_backup, "_walk", lambda root: [*real(root), *(names if root == library else [])])
    stat = Path.stat

    def big(self, **kw):
        return stat(library / "big.stl") if self.name.startswith("nnn") else stat(self, **kw)
    monkeypatch.setattr(Path, "stat", big)
    archive = tmp_path / "a.zip"
    full_backup.create_archive(archive, full_backup.BackupOptions(max_file_mb=1), db_path=_db_of(session_factory), data_dir=data,
                               library_dir=library)
    assert zipfile.ZipFile(archive).getinfo("manifest.json").file_size > 1024 * 1024
    assert len(full_backup.read_manifest(archive).skipped) == 6001


def test_a_path_that_lands_outside_the_staging_folder_is_refused(tmp_path, monkeypatch):
    """The last check, for a name the first one doesn't see through (a separator only the other system knows): the real target."""
    from pathlib import PurePosixPath
    archive = _zip(tmp_path / "bad.zip", _good(**{"data/evil": b"x"}))
    monkeypatch.setattr(full_backup, "_safe_member", lambda n: PurePosixPath("../evil" if n == "data/evil" else n))
    with pytest.raises(full_backup.BackupError, match="unsafe path: 'data/evil'"):
        full_backup.stage_restore(archive, tmp_path)
    assert not (tmp_path / "evil").exists() and full_backup.pending_restore(tmp_path) is None
