"""v101: job history store (BIZ-441).

* `uploaded_files.damaged`: a job history file whose bytes no longer match its recorded hash. Never reused.
The files themselves (pack 3MFs, saved slices, closeout snapshots) are moved out of the library at startup by
`services/job_history.migrate_legacy` (file I/O, idempotent), not here."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 101
name = "job_history"


async def _cols(conn: AsyncConnection) -> set[str]:
    return {r[1] for r in (await conn.execute(text("PRAGMA table_info(uploaded_files)"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    if "damaged" not in await _cols(conn):
        await conn.execute(text("ALTER TABLE uploaded_files ADD COLUMN damaged BOOLEAN NOT NULL DEFAULT 0"))


async def down(conn: AsyncConnection) -> None:
    if "damaged" in await _cols(conn):
        await conn.execute(text("ALTER TABLE uploaded_files DROP COLUMN damaged"))
