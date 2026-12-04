"""job_item_failures.moved_to_project_id (BIZ-353): held parts turned into a new project are resolved "moved", and the failure log
links to the project that took them. Plain integer, no FK (like the failure log's printer_id: a deleted project keeps the history)."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 87
name = "held_parts_moved"


async def up(conn: AsyncConnection) -> None:
    cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(job_item_failures)"))).fetchall()}
    if "moved_to_project_id" not in cols:
        await conn.execute(text("ALTER TABLE job_item_failures ADD COLUMN moved_to_project_id INTEGER"))


async def down(conn: AsyncConnection) -> None:
    cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(job_item_failures)"))).fetchall()}
    if "moved_to_project_id" in cols:
        await conn.execute(text("ALTER TABLE job_item_failures DROP COLUMN moved_to_project_id"))
