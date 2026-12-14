"""v093 (BIZ-414): a printer can be put on hold by Themis itself.

* `printers.hold_kind` / `hold_reason` / `hold_at` — set when the printer is used outside Themis (a print Themis didn't
  send), or, per the settings below, on a severe alarm, a print halted on the printer (filament runout, ...) or a long
  connection loss. The printer claims no queue work until a person resumes it (an external-use hold also ends at
  plate-cleared). NULL = not held.
* `queue_config.hold_alarm_severity` — lowest alarm severity that holds the printer (NULL = alarms never hold).
* `queue_config.hold_on_print_halt` — a print the printer halted (runout, fault) holds it afterwards.
* `queue_config.hold_offline_minutes` — offline at least this long holds it (0 = never).
* `queue_config.hold_on_external_use` — detect prints Themis didn't send (default on).
Idempotent."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 93
name = "printer_holds"

_COLUMNS = (
    ("printers", "hold_kind", "VARCHAR(20)"),
    ("printers", "hold_reason", "VARCHAR(255)"),
    ("printers", "hold_at", "VARCHAR(40)"),
    ("queue_config", "hold_alarm_severity", "VARCHAR(10)"),
    ("queue_config", "hold_on_print_halt", "BOOLEAN NOT NULL DEFAULT 0"),
    ("queue_config", "hold_offline_minutes", "INTEGER NOT NULL DEFAULT 0"),
    ("queue_config", "hold_on_external_use", "BOOLEAN NOT NULL DEFAULT 1"),
)


async def _cols(conn: AsyncConnection, table: str) -> set[str]:
    return {r[1] for r in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    for table, col, ddl in _COLUMNS:
        if col not in await _cols(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


async def down(conn: AsyncConnection) -> None:
    for table, col, _ in _COLUMNS:
        if col in await _cols(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {col}"))
