"""v102: `file_parts` holds one name per file target and goes with its file."""
import pytest
from sqlalchemy import exc, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations import v102_file_parts as v102


@pytest.fixture
async def conn(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    async with engine.connect() as c:
        await c.execute(text("PRAGMA foreign_keys=ON"))
        await c.execute(text("CREATE TABLE uploaded_files (id INTEGER PRIMARY KEY)"))
        await c.execute(text("INSERT INTO uploaded_files (id) VALUES (1), (2)"))
        yield c
    await engine.dispose()


_INSERT = "INSERT INTO file_parts (file_id, target_kind, target_ref, name, created_at) VALUES (:f, :k, :r, :n, 't')"


async def test_one_name_per_target_and_names_go_with_the_file(conn):
    await v102.up(conn)
    await v102.up(conn)                                                             # idempotent
    await conn.execute(text("PRAGMA foreign_keys=ON"))
    for f, k, r, n in [(1, "file", "", "Kit"), (1, "3mf_object", "8", "Lid"), (1, "3mf_object", "9", "Lid"), (2, "file", "", "Lid")]:
        await conn.execute(text(_INSERT), {"f": f, "k": k, "r": r, "n": n})
    with pytest.raises(exc.IntegrityError):
        await conn.execute(text(_INSERT), {"f": 1, "k": "3mf_object", "r": "8", "n": "Other"})
    await conn.execute(text("DELETE FROM uploaded_files WHERE id = 1"))
    assert (await conn.execute(text("SELECT file_id, name FROM file_parts"))).all() == [(2, "Lid")]


async def test_down_removes_it(conn):
    await v102.up(conn)
    await v102.down(conn)
    await v102.down(conn)
    assert (await conn.execute(text("SELECT COUNT(*) FROM sqlite_master WHERE name = 'file_parts'"))).scalar_one() == 0
