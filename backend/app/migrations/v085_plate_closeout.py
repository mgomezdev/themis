"""Plate closeout on a plate map (BIZ-404).

* `gcode_files.plate_objects` / `jobs.plate_objects`: the sliced plate's object labels + footprints (+ bed), read from the
  artifact by the format provider; copied to the job when it starts printing so closeout can draw it later.
* `jobs.skipped_objects`: labels skipped during the print (written by BIZ-396; closeout starts them red).
* `jobs.plate_closeout`: the per-object states the operator recorded at closeout (and whether a snapshot was saved).
* `job_item_failures.quantity_not_printed`: parts marked "did not print": requeued, never counted as failures.
"""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 85
name = "plate_closeout"

_COLUMNS = (
    ("gcode_files", "plate_objects", "JSON"),
    ("jobs", "plate_objects", "JSON"),
    ("jobs", "skipped_objects", "JSON"),
    ("jobs", "plate_closeout", "JSON"),
    ("job_item_failures", "quantity_not_printed", "INTEGER NOT NULL DEFAULT 0"),
)


async def _cols(conn: AsyncConnection, table: str) -> set[str]:
    return {r[1] for r in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    for table, col, ddl in _COLUMNS:
        if col not in await _cols(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


async def down(conn: AsyncConnection) -> None:
    for table, col, _ in reversed(_COLUMNS):
        if col in await _cols(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {col}"))
