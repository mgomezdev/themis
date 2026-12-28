"""v108: `jobs.printed_seconds`, how long the print really took on the printer. NULL = not measured."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 108
name = "job_printed_seconds"


async def _cols(conn: AsyncConnection) -> set[str]:
    return {r[1] for r in (await conn.execute(text("PRAGMA table_info(jobs)"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    if "printed_seconds" not in await _cols(conn):
        await conn.execute(text("ALTER TABLE jobs ADD COLUMN printed_seconds INTEGER"))


async def down(conn: AsyncConnection) -> None:
    if "printed_seconds" in await _cols(conn):
        await conn.execute(text("ALTER TABLE jobs DROP COLUMN printed_seconds"))
