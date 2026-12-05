"""jobs.planned_printer_id (BIZ-397): the printer a person planned a queued job for on the fleet timeline. While that printer is
eligible the queue gives the job only to it. Plain integer, no FK (like printers.schedule_id: SQLite can't drop a FK'd column);
deleting a printer clears it in code."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 90
name = "job_planned_printer"


async def _cols(conn: AsyncConnection) -> set[str]:
    return {r[1] for r in (await conn.execute(text("PRAGMA table_info(jobs)"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    if "planned_printer_id" not in await _cols(conn):
        await conn.execute(text("ALTER TABLE jobs ADD COLUMN planned_printer_id INTEGER"))


async def down(conn: AsyncConnection) -> None:
    if "planned_printer_id" in await _cols(conn):
        await conn.execute(text("ALTER TABLE jobs DROP COLUMN planned_printer_id"))
