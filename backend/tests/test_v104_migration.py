"""v104: `uploaded_files.removed`, off for every file there is."""
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations import v104_removed_files as v104


@pytest.fixture
async def conn(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    async with engine.connect() as c:
        await c.execute(text("CREATE TABLE uploaded_files (id INTEGER PRIMARY KEY, missing BOOLEAN)"))
        await c.execute(text("INSERT INTO uploaded_files VALUES (1, 0), (2, 1)"))
        yield c
    await engine.dispose()


async def test_up_adds_the_flag_and_leaves_missing_files_lost(conn):
    await v104.up(conn)
    await v104.up(conn)                                                             # idempotent
    assert (await conn.execute(text("SELECT id, missing, removed FROM uploaded_files ORDER BY id"))).all() == [(1, 0, 0), (2, 1, 0)]


async def test_down_takes_it_out(conn):
    await v104.up(conn)
    await v104.down(conn)
    await v104.down(conn)
    assert {r[1] for r in (await conn.execute(text("PRAGMA table_info(uploaded_files)"))).all()} == {"id", "missing"}
