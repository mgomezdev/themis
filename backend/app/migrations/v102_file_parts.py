"""v102: `file_parts`, the part names a person gives a library file or the plates / objects of a 3MF."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 102
name = "file_parts"


async def up(conn: AsyncConnection) -> None:
    await conn.execute(text("""
        CREATE TABLE IF NOT EXISTS file_parts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER NOT NULL REFERENCES uploaded_files(id) ON DELETE CASCADE,
            target_kind VARCHAR(20) NOT NULL DEFAULT 'file',
            target_ref VARCHAR(64) NOT NULL DEFAULT '',
            target_label VARCHAR(255),
            name VARCHAR(255) NOT NULL,
            created_at VARCHAR(40) NOT NULL,
            UNIQUE (file_id, target_kind, target_ref)
        )"""))


async def down(conn: AsyncConnection) -> None:
    await conn.execute(text("DROP TABLE IF EXISTS file_parts"))
