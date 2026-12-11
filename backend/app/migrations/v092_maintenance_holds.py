"""v092 (BIZ-413): maintenance can hold a printer's queue, and every mark-done is kept.

* `maintenance_items.can_hold` — the activity may hold the printer's queue once it is far enough overdue (default off: it
  only warns).
* `maintenance_triggers.hold_after` — how far past due (in the trigger's own unit: days/hours/weeks/months for calendar,
  print hours, jobs) the activity may run before the warning becomes a hold. NULL = hold as soon as it is due.
* `printer_maintenance_state.snoozed_until` — a held printer's hold is lifted until this time.
* `maintenance_history` — one row per mark-done: when, note, and the printer's print hours / job count at the time.
Idempotent."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 92
name = "maintenance_holds"

_COLUMNS = (
    ("maintenance_items", "can_hold", "BOOLEAN NOT NULL DEFAULT 0"),
    ("maintenance_triggers", "hold_after", "FLOAT"),
    ("printer_maintenance_state", "snoozed_until", "VARCHAR(40)"),
)


async def _cols(conn: AsyncConnection, table: str) -> set[str]:
    return {r[1] for r in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    for table, col, ddl in _COLUMNS:
        if col not in await _cols(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
    await conn.execute(text("""
        CREATE TABLE IF NOT EXISTS maintenance_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            printer_id INTEGER NOT NULL REFERENCES printers(id) ON DELETE CASCADE,
            maintenance_item_id INTEGER NOT NULL REFERENCES maintenance_items(id) ON DELETE CASCADE,
            done_at VARCHAR(40) NOT NULL,
            note TEXT,
            print_seconds INTEGER NOT NULL DEFAULT 0,
            job_count INTEGER NOT NULL DEFAULT 0
        )"""))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_maintenance_history_printer "
                            "ON maintenance_history (printer_id, maintenance_item_id)"))


async def down(conn: AsyncConnection) -> None:
    await conn.execute(text("DROP TABLE IF EXISTS maintenance_history"))
    for table, col, _ in _COLUMNS:
        if col in await _cols(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {col}"))
