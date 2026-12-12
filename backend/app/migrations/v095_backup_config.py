"""v095 (BIZ-415): scheduled full backups.

`backup_config` (one row, id=1): whether scheduled backups run, how often, how many archives to keep, the folder (NULL =
<data dir>/backups), whether library files and credentials go in, and the last run's time / error.
Idempotent."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 95
name = "backup_config"


async def up(conn: AsyncConnection) -> None:
    await conn.execute(text(
        "CREATE TABLE IF NOT EXISTS backup_config ("
        " id INTEGER PRIMARY KEY,"
        " enabled BOOLEAN NOT NULL DEFAULT 0,"
        " interval_hours INTEGER NOT NULL DEFAULT 24,"
        " keep INTEGER NOT NULL DEFAULT 7,"
        " folder VARCHAR(1024),"
        " include_library BOOLEAN NOT NULL DEFAULT 1,"
        " include_credentials BOOLEAN NOT NULL DEFAULT 0,"
        " max_file_mb INTEGER NOT NULL DEFAULT 0,"
        " last_run_at VARCHAR(40),"
        " last_error VARCHAR(1024))"))


async def down(conn: AsyncConnection) -> None:
    await conn.execute(text("DROP TABLE IF EXISTS backup_config"))
