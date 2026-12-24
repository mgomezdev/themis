"""v103: the part library. `parts` (printed, purchased or an assembly), `part_files` (what makes a printed part), `part_components`
(what an assembly is made of), and `library_part_id` on a project's items and non-printed parts.

The names given to files (v102 `file_parts`) become printed parts with those files, one part per name, and that table goes: a
file's part names are now read from the library."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 103
name = "part_library"
reshapes_schema = True   # `down` brings v102's table back

_LINKED = ("project_items", "project_parts")


async def _exists(conn: AsyncConnection, table: str) -> bool:
    return (await conn.execute(text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:t"), {"t": table})).first() is not None


async def _has_link(conn: AsyncConnection, table: str) -> bool:
    return any(r[1] == "library_part_id" for r in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall())


async def up(conn: AsyncConnection) -> None:
    await conn.execute(text("""
        CREATE TABLE IF NOT EXISTS parts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(255) NOT NULL,
            name_key VARCHAR(255) NOT NULL UNIQUE,
            kind VARCHAR(20) NOT NULL DEFAULT 'printed',
            part_number VARCHAR(120),
            supplier VARCHAR(255),
            url VARCHAR(2000),
            unit_cost FLOAT,
            notes TEXT,
            default_file_id INTEGER REFERENCES uploaded_files(id) ON DELETE SET NULL,
            created_at VARCHAR(40) NOT NULL,
            updated_at VARCHAR(40) NOT NULL
        )"""))
    await conn.execute(text("""
        CREATE TABLE IF NOT EXISTS part_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            part_id INTEGER NOT NULL REFERENCES parts(id) ON DELETE CASCADE,
            file_id INTEGER NOT NULL REFERENCES uploaded_files(id) ON DELETE CASCADE,
            target_kind VARCHAR(20) NOT NULL DEFAULT 'file',
            target_ref VARCHAR(64) NOT NULL DEFAULT '',
            target_label VARCHAR(255),
            created_at VARCHAR(40) NOT NULL,
            UNIQUE (file_id, target_kind, target_ref)
        )"""))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_part_files_part_id ON part_files (part_id)"))
    await conn.execute(text("""
        CREATE TABLE IF NOT EXISTS part_components (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            assembly_id INTEGER NOT NULL REFERENCES parts(id) ON DELETE CASCADE,
            part_id INTEGER NOT NULL REFERENCES parts(id) ON DELETE RESTRICT,
            quantity INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0,
            UNIQUE (assembly_id, part_id)
        )"""))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_part_components_part_id ON part_components (part_id)"))
    for table in _LINKED:
        if await _exists(conn, table) and not await _has_link(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN library_part_id INTEGER"))
    if not await _exists(conn, "file_parts"):
        return
    ids: dict[str, int] = {}
    for r in (await conn.execute(text("SELECT * FROM file_parts ORDER BY id"))).mappings().all():
        key = " ".join(r["name"].split()).casefold()
        if key not in ids:
            ids[key] = (await conn.execute(
                text("INSERT INTO parts (name, name_key, kind, created_at, updated_at) VALUES (:n, :k, 'printed', :t, :t) RETURNING id"),
                {"n": r["name"], "k": key, "t": r["created_at"]})).scalar_one()
        await conn.execute(text(
            "INSERT INTO part_files (part_id, file_id, target_kind, target_ref, target_label, created_at) "
            "VALUES (:p, :f, :k, :r, :l, :t)"),
            {"p": ids[key], "f": r["file_id"], "k": r["target_kind"], "r": r["target_ref"], "l": r["target_label"], "t": r["created_at"]})
    await conn.execute(text("DROP TABLE file_parts"))


async def down(conn: AsyncConnection) -> None:
    """Back to names on files. Parts without a file, purchased parts and assemblies have no place there and are lost."""
    from . import v102_file_parts
    if not await _exists(conn, "parts"):
        return
    await v102_file_parts.create_table(conn)
    await conn.execute(text(
        "INSERT INTO file_parts (file_id, target_kind, target_ref, target_label, name, created_at) "
        "SELECT f.file_id, f.target_kind, f.target_ref, f.target_label, p.name, f.created_at "
        "FROM part_files f JOIN parts p ON p.id = f.part_id ORDER BY f.id"))
    for table in _LINKED:
        if await _exists(conn, table) and await _has_link(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN library_part_id"))
    for table in ("part_components", "part_files", "parts"):
        await conn.execute(text(f"DROP TABLE IF EXISTS {table}"))
