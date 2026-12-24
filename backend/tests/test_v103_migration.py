"""v103: names given to files become parts of the library; a part outlives its files."""
import pytest
from sqlalchemy import exc, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations import v102_file_parts as v102, v103_part_library as v103


@pytest.fixture
async def conn(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    async with engine.connect() as c:
        await c.execute(text("PRAGMA foreign_keys=ON"))
        for ddl in ("uploaded_files (id INTEGER PRIMARY KEY)", "project_items (id INTEGER PRIMARY KEY)",
                    "project_parts (id INTEGER PRIMARY KEY)"):
            await c.execute(text(f"CREATE TABLE {ddl}"))
        await c.execute(text("INSERT INTO uploaded_files (id) VALUES (1), (2)"))
        await v102.up(c)
        for f, k, r, label, n in [(1, "3mf_object", "8", "lid_a", "Lid"), (1, "3mf_object", "9", None, "Lid"),
                                  (1, "3mf_plate", "2", "Plate 2", "Base"), (2, "file", "", None, "lid")]:
            await c.execute(text("INSERT INTO file_parts (file_id, target_kind, target_ref, target_label, name, created_at) "
                                 "VALUES (:f, :k, :r, :l, :n, 't')"), {"f": f, "k": k, "r": r, "l": label, "n": n})
        yield c
    await engine.dispose()


async def _rows(conn, sql: str) -> list[tuple]:
    return [tuple(r) for r in (await conn.execute(text(sql))).all()]


_LINKS = ("SELECT p.name, f.file_id, f.target_kind, f.target_ref, f.target_label FROM part_files f "
          "JOIN parts p ON p.id = f.part_id ORDER BY f.id")


async def test_names_become_parts_with_their_files(conn):
    await v103.up(conn)
    await v103.up(conn)                                                             # idempotent
    assert await _rows(conn, "SELECT name, name_key, kind, default_file_id FROM parts ORDER BY id") == [
        ("Lid", "lid", "printed", None), ("Base", "base", "printed", None)]
    assert await _rows(conn, _LINKS) == [("Lid", 1, "3mf_object", "8", "lid_a"), ("Lid", 1, "3mf_object", "9", None),
                                         ("Base", 1, "3mf_plate", "2", "Plate 2"), ("Lid", 2, "file", "", None)]
    assert await _rows(conn, "SELECT name FROM sqlite_master WHERE name = 'file_parts'") == []


async def test_a_file_takes_its_links_and_default_with_it_and_a_part_in_an_assembly_stays(conn):
    await v103.up(conn)
    await conn.execute(text("UPDATE parts SET default_file_id = 2 WHERE name = 'Lid'"))
    await conn.execute(text("DELETE FROM uploaded_files WHERE id = 2"))
    assert await _rows(conn, "SELECT name, default_file_id FROM parts ORDER BY id") == [("Lid", None), ("Base", None)]
    assert len(await _rows(conn, _LINKS)) == 3
    await conn.execute(text("INSERT INTO part_components (assembly_id, part_id) VALUES (2, 1)"))
    with pytest.raises(exc.IntegrityError):
        await conn.execute(text("DELETE FROM parts WHERE id = 1"))                  # an assembly uses it
    await conn.execute(text("DELETE FROM parts WHERE id = 2"))
    await conn.execute(text("DELETE FROM parts WHERE id = 1"))
    assert await _rows(conn, _LINKS) == []


async def test_down_puts_the_names_back_on_the_files(conn):
    await v103.up(conn)
    await v103.down(conn)
    await v103.down(conn)
    assert await _rows(conn, "SELECT file_id, target_ref, name FROM file_parts ORDER BY id") == [
        (1, "8", "Lid"), (1, "9", "Lid"), (1, "2", "Base"), (2, "", "Lid")]
    assert await _rows(conn, "SELECT name FROM sqlite_master WHERE name IN ('parts', 'part_files', 'part_components')") == []
    assert [r[1] for r in await _rows(conn, "PRAGMA table_info(project_items)")] == ["id"]
