"""v105: `uploaded_files.removed`: a person removed the file and its row only stays for the job history. Without it a file that was
lost and one that was deleted on purpose look the same (both `missing`)."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 105
name = "removed_files"


async def _cols(conn: AsyncConnection) -> set[str]:
    return {r[1] for r in (await conn.execute(text("PRAGMA table_info(uploaded_files)"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    if "removed" not in await _cols(conn):
        await conn.execute(text("ALTER TABLE uploaded_files ADD COLUMN removed BOOLEAN NOT NULL DEFAULT 0"))


async def down(conn: AsyncConnection) -> None:
    if "removed" in await _cols(conn):
        await conn.execute(text("ALTER TABLE uploaded_files DROP COLUMN removed"))
