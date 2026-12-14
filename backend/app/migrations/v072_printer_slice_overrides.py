"""printers.slice_overrides: per-printer slicer setting overrides (curated keys -> value, e.g. {"brim_type": "outer_only"}), applied
under the job's own overrides and the project file's own preset changes. NULL = none. Idempotent."""
from __future__ import annotations
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 72
name = "printer_slice_overrides"


async def up(conn: AsyncConnection) -> None:
    cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(printers)"))).fetchall()}
    if "slice_overrides" not in cols:
        await conn.execute(text("ALTER TABLE printers ADD COLUMN slice_overrides JSON"))


async def down(conn: AsyncConnection) -> None:
    cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(printers)"))).fetchall()}
    if "slice_overrides" in cols:
        await conn.execute(text("ALTER TABLE printers DROP COLUMN slice_overrides"))
