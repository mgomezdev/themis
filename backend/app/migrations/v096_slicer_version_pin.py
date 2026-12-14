"""v096 (BIZ-416): pin a printer to a slicer engine version.

* `printers.pinned_slicer_version` — the engine release this printer always slices with (NULL = the provider's default).
* `sliced_versions.slicer_pinned` — the version was sliced with a pinned release, so a later default upgrade never makes
  it stale (its `slicer_version` is the pin, not the default of the day).
Idempotent."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 96
name = "slicer_version_pin"

_COLUMNS = (
    ("printers", "pinned_slicer_version", "VARCHAR(64)"),
    ("sliced_versions", "slicer_pinned", "BOOLEAN NOT NULL DEFAULT 0"),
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
