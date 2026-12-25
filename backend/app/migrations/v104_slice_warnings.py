"""v104: `slice_warnings` on a job and on a saved slice: what the slicer warned about (e.g. a broken mesh it repaired)."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 104
name = "slice_warnings"

_TABLES = ("jobs", "sliced_versions")


async def _has_column(conn: AsyncConnection, table: str) -> bool:
    return any(r[1] == "slice_warnings" for r in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall())


async def up(conn: AsyncConnection) -> None:
    for table in _TABLES:
        if not await _has_column(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN slice_warnings JSON"))


async def down(conn: AsyncConnection) -> None:
    for table in _TABLES:
        if await _has_column(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN slice_warnings"))
