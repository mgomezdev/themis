"""v085: stored out-of-set severity / order_type / trigger unit are normalised, members are untouched, and a second run changes nothing."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations import v085_normalize_open_strings as migration


async def test_v085_normalises_unknown_values_keeps_members_and_is_idempotent(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE printer_alarms (id INTEGER PRIMARY KEY, severity TEXT NOT NULL)"))
            await conn.execute(text("INSERT INTO printer_alarms VALUES (1,'info'),(2,'warning'),(3,'error'),(4,'fatal'),(5,'CRITICAL'),(6,''),(7,'Warning'),(8,'gibberish'),(9,'warn')"))
            await conn.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY, order_type TEXT NOT NULL)"))
            await conn.execute(text("INSERT INTO projects VALUES (1,'customer'),(2,'internal'),(3,'standard')"))
            await conn.execute(text("CREATE TABLE orders (id INTEGER PRIMARY KEY, order_type TEXT NOT NULL)"))
            await conn.execute(text("INSERT INTO orders VALUES (1,'customer'),(2,'internal'),(3,'Customer')"))
            await conn.execute(text("CREATE TABLE maintenance_triggers (id INTEGER PRIMARY KEY, trigger_type TEXT, unit TEXT)"))
            await conn.execute(text(
                "INSERT INTO maintenance_triggers VALUES (1,'calendar','hours'),(2,'calendar','days'),(3,'calendar','weeks'),"
                "(4,'calendar','months'),(5,'calendar','fortnights'),(6,'job_count',NULL),(7,'job_time','months'),"
                "(8,'job_count','fortnights'),(9,'calendar',NULL)"))

            for _ in range(2):                                           # the second run is a no-op
                await migration.up(conn)
                assert [r[0] for r in (await conn.execute(text("SELECT severity FROM printer_alarms ORDER BY id"))).all()] == [
                    "info", "warning", "error", "fatal", "fatal", "fatal", "warning", "fatal", "warning"]
                assert [r[0] for r in (await conn.execute(text("SELECT order_type FROM projects ORDER BY id"))).all()] == [
                    "customer", "internal", "internal"]
                assert [r[0] for r in (await conn.execute(text("SELECT order_type FROM orders ORDER BY id"))).all()] == [
                    "customer", "internal", "internal"]
                assert [r[0] for r in (await conn.execute(text("SELECT unit FROM maintenance_triggers ORDER BY id"))).all()] == [
                    "hours", "days", "weeks", "months", "days", None, "months", None, None]
    finally:
        await engine.dispose()


async def test_v085_skips_tables_an_old_install_does_not_have(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bare.db'}")
    try:
        async with engine.begin() as conn:
            await migration.up(conn)
            await migration.down(conn)
            assert (await conn.execute(text("SELECT count(*) FROM sqlite_master"))).scalar_one() == 0     # nothing created
    finally:
        await engine.dispose()


async def test_a_stored_out_of_set_row_is_served_normalised_after_the_migration_runs(session_factory, client, create_printer):
    """The full path: an old install holds an out-of-set alarm severity; after v085 the list route serves a closed value."""
    from sqlalchemy import update
    from app.models import PrinterAlarm
    from app.services import alarms as alarm_service
    from app.services.abstract_printer_client import Alarm
    pid = await create_printer()
    async with session_factory() as s:
        await alarm_service.reconcile(s, pid, [Alarm(code="OLD", severity="warning", message="m")])
        await s.execute(update(PrinterAlarm).values(severity="legacy-plugin-severity"))
        await s.commit()
    async with session_factory() as s:
        conn = await s.connection()
        await migration.up(conn)
        await s.commit()
    assert [a["severity"] for a in (await client.get("/api/v1/alarms")).json()] == ["fatal"]


def test_v085_is_registered_with_the_runner():
    from app.migrations import runner
    assert (migration.version, migration.name) == (85, "normalize_open_strings")
    assert runner.v085_normalize_open_strings is migration
