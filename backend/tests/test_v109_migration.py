"""v109: indexes on the hot columns, and one customer per email whatever its case."""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations import v109_core_indexes as v109
from tests.migration_helpers import fresh_db_at_head, rollback_to


@pytest.fixture
async def conn(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{await fresh_db_at_head(tmp_path / 'db.sqlite')}")
    async with engine.connect() as c:
        await rollback_to(c, 108)
        yield c
    await engine.dispose()


async def _indexes(conn) -> set[str]:
    return {r[0] for r in (await conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'index'"))).all()}


async def _customer(conn, email):
    await conn.execute(text("INSERT INTO customers (name, email, password_hash, enabled, created_at) VALUES ('x', :e, '', 1, 't')"), {"e": email})


WANTED = {i[0] for i in v109.INDEXES} | {v109.EMAIL_INDEX}


async def test_up_and_down(conn):
    assert not WANTED & await _indexes(conn)
    await v109.up(conn)
    await v109.up(conn)                                                             # idempotent
    assert WANTED <= await _indexes(conn)
    await v109.down(conn)
    assert not WANTED & await _indexes(conn)


async def test_an_email_is_taken_in_any_case_but_customers_without_one_are_free(conn):
    await v109.up(conn)
    for email in ("a@example.test", None, None):
        await _customer(conn, email)
    with pytest.raises(IntegrityError, match="ux_customers_email_lower"):
        await _customer(conn, "A@Example.test")


async def test_emails_that_already_clash_do_not_stop_the_upgrade(conn):
    await _customer(conn, "a@example.test")
    await _customer(conn, "A@example.test")
    await v109.up(conn)
    assert WANTED <= await _indexes(conn)
    assert (await conn.execute(text("SELECT COUNT(*) FROM customers"))).scalar() == 2


async def test_the_queue_query_uses_its_index(conn):
    await v109.up(conn)
    plan = (await conn.execute(text("EXPLAIN QUERY PLAN SELECT * FROM jobs WHERE status = 'queued' ORDER BY queue_position"))).all()
    assert "ix_jobs_status_queue_position" in str(plan)
