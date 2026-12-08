"""v091: `file_links` (BIZ-392): a person's link from a pre-sliced library file (.gcode / .gcode.3mf, e.g. one added from a
printer's history) to the library model files it prints, so the file shows what it makes and its completed prints count for
those models. Separate from `sliced_versions`, which is the slice cache and must only hold Themis's own slices."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 91
name = "file_links"


async def up(conn: AsyncConnection) -> None:
    await conn.execute(text("""
        CREATE TABLE IF NOT EXISTS file_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sliced_file_id INTEGER NOT NULL REFERENCES uploaded_files(id) ON DELETE CASCADE,
            model_file_id INTEGER NOT NULL REFERENCES uploaded_files(id) ON DELETE CASCADE,
            created_at VARCHAR(40) NOT NULL,
            UNIQUE (sliced_file_id, model_file_id)
        )"""))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_file_links_model_file_id ON file_links (model_file_id)"))


async def down(conn: AsyncConnection) -> None:
    await conn.execute(text("DROP TABLE IF EXISTS file_links"))
