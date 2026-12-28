"""v107: `jobs.name`, empty for every job there is."""
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations import v107_job_name as v107


@pytest.fixture
async def conn(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    async with engine.connect() as c:
        await c.execute(text("CREATE TABLE jobs (id INTEGER PRIMARY KEY, status VARCHAR(20))"))
        await c.execute(text("INSERT INTO jobs VALUES (1, 'complete')"))
        yield c
    await engine.dispose()


async def test_up_adds_an_empty_name(conn):
    await v107.up(conn)
    await v107.up(conn)                                                             # idempotent
    assert (await conn.execute(text("SELECT id, status, name FROM jobs"))).all() == [(1, "complete", None)]


async def test_down_takes_it_out(conn):
    await v107.up(conn)
    await v107.down(conn)
    await v107.down(conn)
    assert {r[1] for r in (await conn.execute(text("PRAGMA table_info(jobs)"))).all()} == {"id", "status"}
