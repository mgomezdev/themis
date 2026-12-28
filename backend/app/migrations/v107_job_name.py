"""v107: `jobs.name`, the name a person gave the job. NULL = show the default ("Plate N")."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 107
name = "job_name"


async def _cols(conn: AsyncConnection) -> set[str]:
    return {r[1] for r in (await conn.execute(text("PRAGMA table_info(jobs)"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    if "name" not in await _cols(conn):
        await conn.execute(text("ALTER TABLE jobs ADD COLUMN name VARCHAR(120)"))


async def down(conn: AsyncConnection) -> None:
    if "name" in await _cols(conn):
        await conn.execute(text("ALTER TABLE jobs DROP COLUMN name"))
