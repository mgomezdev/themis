"""jobs.not_before (don't start before this UTC instant) and printers.quiet_start/quiet_end (server-local HH:MM window when a printer won't start new jobs)."""
from __future__ import annotations
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 29
name = "job_schedule"


async def up(conn: AsyncConnection) -> None:
    job_cols = {row[1] for row in (await conn.execute(text("PRAGMA table_info(jobs)"))).fetchall()}
    if "not_before" not in job_cols:
        await conn.execute(text("ALTER TABLE jobs ADD COLUMN not_before TEXT"))
    printer_cols = {row[1] for row in (await conn.execute(text("PRAGMA table_info(printers)"))).fetchall()}
    superseded = (await conn.execute(text(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'availability_schedules'"))).first() is not None
    if superseded:              # v089 replaced quiet hours with availability schedules and dropped these columns
        return
    if "quiet_start" not in printer_cols:
        await conn.execute(text("ALTER TABLE printers ADD COLUMN quiet_start TEXT"))
    if "quiet_end" not in printer_cols:
        await conn.execute(text("ALTER TABLE printers ADD COLUMN quiet_end TEXT"))


async def down(conn: AsyncConnection) -> None:
    printer_cols = {row[1] for row in (await conn.execute(text("PRAGMA table_info(printers)"))).fetchall()}
    for col in ("quiet_end", "quiet_start"):
        if col in printer_cols:
            await conn.execute(text(f"ALTER TABLE printers DROP COLUMN {col}"))
    await conn.execute(text("ALTER TABLE jobs DROP COLUMN not_before"))
