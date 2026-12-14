"""v097: backups never hold a credential in plain text, so `backup_config.include_credentials` is dropped."""
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations import v097_backup_no_credentials as v097
from app.migrations.runner import run_migrations
from tests.v032_fixture import build_v032_fixture_db


@pytest.fixture
async def conn(tmp_path):
    path = await build_v032_fixture_db(tmp_path / "v032.db")
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as c:
        await run_migrations(c)
    c = await engine.connect()
    yield c
    await c.close()
    await engine.dispose()


async def _cols(conn) -> set[str]:
    return {r[1] for r in (await conn.execute(text("PRAGMA table_info(backup_config)"))).fetchall()}


async def test_drops_the_credentials_option_keeping_the_rest(conn):
    assert "include_credentials" not in await _cols(conn) and "include_library" in await _cols(conn)


async def test_down_then_up_round_trips_and_is_idempotent(conn):
    await v097.down(conn)
    assert "include_credentials" in await _cols(conn)
    await v097.up(conn)
    await v097.up(conn)
    assert "include_credentials" not in await _cols(conn)
