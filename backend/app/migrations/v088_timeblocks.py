"""Priority timeblocks (BIZ-402): named recurring windows (days of week + start/end time) in which the queue claims long jobs
ahead of queue order. Fleet-wide. Idempotent."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 88
name = "timeblocks"


async def up(conn: AsyncConnection) -> None:
    await conn.execute(text("""
        CREATE TABLE IF NOT EXISTS timeblocks (
            id INTEGER PRIMARY KEY,
            name VARCHAR(80) NOT NULL,
            days JSON NOT NULL,
            start_time VARCHAR(5) NOT NULL,
            end_time VARCHAR(5) NOT NULL,
            long_job_minutes INTEGER NOT NULL DEFAULT 240,
            enabled BOOLEAN NOT NULL DEFAULT 1,
            created_at VARCHAR(32) NOT NULL
        )"""))


async def down(conn: AsyncConnection) -> None:
    await conn.execute(text("DROP TABLE IF EXISTS timeblocks"))
