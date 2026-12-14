"""v097: backups never hold a credential in plain text, so `backup_config.include_credentials` goes. Idempotent."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 97
name = "backup_no_credentials"
reshapes_schema = True   # `down` re-adds the column, so the generic "rollback only removes schema" check skips it


async def _cols(conn: AsyncConnection) -> set[str]:
    return {r[1] for r in (await conn.execute(text("PRAGMA table_info(backup_config)"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    if "include_credentials" in await _cols(conn):
        await conn.execute(text("ALTER TABLE backup_config DROP COLUMN include_credentials"))


async def down(conn: AsyncConnection) -> None:
    if "include_credentials" not in await _cols(conn):
        await conn.execute(text("ALTER TABLE backup_config ADD COLUMN include_credentials BOOLEAN NOT NULL DEFAULT 0"))
