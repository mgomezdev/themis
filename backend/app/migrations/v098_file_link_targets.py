"""v098: `file_links` names the part of a 3MF a pre-sliced file prints (BIZ-392 follow-up): `target_kind` (`file` |
`3mf_plate` | `3mf_object`), `target_ref` (plate number / object id, '' for a whole file) and `target_label` (display).
SQLite cannot drop the old (sliced, model) unique constraint, so the table is rebuilt; existing links become whole-file."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 98
name = "file_link_targets"
reshapes_schema = True   # rebuilds a table (tests/test_migrations.py skips it when it looks for a remove-only rollback)


async def up(conn: AsyncConnection) -> None:
    cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(file_links)"))).all()}
    if "target_kind" in cols:
        return
    await conn.execute(text("""
        CREATE TABLE file_links_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sliced_file_id INTEGER NOT NULL REFERENCES uploaded_files(id) ON DELETE CASCADE,
            model_file_id INTEGER NOT NULL REFERENCES uploaded_files(id) ON DELETE CASCADE,
            target_kind VARCHAR(20) NOT NULL DEFAULT 'file',
            target_ref VARCHAR(64) NOT NULL DEFAULT '',
            target_label VARCHAR(255),
            created_at VARCHAR(40) NOT NULL,
            UNIQUE (sliced_file_id, model_file_id, target_kind, target_ref)
        )"""))
    await conn.execute(text("""
        INSERT INTO file_links_new (id, sliced_file_id, model_file_id, created_at)
        SELECT id, sliced_file_id, model_file_id, created_at FROM file_links"""))
    await conn.execute(text("DROP TABLE file_links"))
    await conn.execute(text("ALTER TABLE file_links_new RENAME TO file_links"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_file_links_model_file_id ON file_links (model_file_id)"))


async def down(conn: AsyncConnection) -> None:
    """Back to one whole-file link per (sliced, model) pair: the earliest of a file's part links stands for it."""
    cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(file_links)"))).all()}
    if "target_kind" not in cols:
        return
    await conn.execute(text("""
        CREATE TABLE file_links_old (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sliced_file_id INTEGER NOT NULL REFERENCES uploaded_files(id) ON DELETE CASCADE,
            model_file_id INTEGER NOT NULL REFERENCES uploaded_files(id) ON DELETE CASCADE,
            created_at VARCHAR(40) NOT NULL,
            UNIQUE (sliced_file_id, model_file_id)
        )"""))
    await conn.execute(text("""
        INSERT INTO file_links_old (id, sliced_file_id, model_file_id, created_at)
        SELECT id, sliced_file_id, model_file_id, created_at FROM file_links
        WHERE id IN (SELECT MIN(id) FROM file_links GROUP BY sliced_file_id, model_file_id)"""))
    await conn.execute(text("DROP TABLE file_links"))
    await conn.execute(text("ALTER TABLE file_links_old RENAME TO file_links"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_file_links_model_file_id ON file_links (model_file_id)"))
