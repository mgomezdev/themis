"""v098: `file_links` gains a target (a 3MF's plate or object); links made before it stay, as whole-file links."""
import pytest
from sqlalchemy import exc, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations import v091_file_links as v091
from app.migrations import v098_file_link_targets as v098


@pytest.fixture
async def conn(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    async with engine.begin() as c:
        await c.execute(text("PRAGMA foreign_keys=ON"))
        await c.execute(text("CREATE TABLE uploaded_files (id INTEGER PRIMARY KEY)"))
        await c.execute(text("INSERT INTO uploaded_files (id) VALUES (1), (2), (3)"))
        await v091.up(c)
        await c.execute(text("INSERT INTO file_links (sliced_file_id, model_file_id, created_at) VALUES (1, 2, 't1'), (1, 3, 't2')"))
    c = await engine.connect()
    yield c
    await c.close()
    await engine.dispose()


async def test_keeps_old_links_as_whole_file_and_allows_several_parts_of_one_file(conn):
    await v098.up(conn)
    await v098.up(conn)                                                             # idempotent
    rows = (await conn.execute(text(
        "SELECT sliced_file_id, model_file_id, target_kind, target_ref, target_label, created_at FROM file_links ORDER BY id"))).all()
    assert [tuple(r) for r in rows] == [(1, 2, "file", "", None, "t1"), (1, 3, "file", "", None, "t2")]

    await conn.execute(text("INSERT INTO file_links (sliced_file_id, model_file_id, target_kind, target_ref, created_at) "
                            "VALUES (1, 2, '3mf_plate', '2', 't3')"))               # a second part of file 2: the old pair key is gone
    with pytest.raises(exc.IntegrityError):
        await conn.execute(text("INSERT INTO file_links (sliced_file_id, model_file_id, target_kind, target_ref, created_at) "
                                "VALUES (1, 2, '3mf_plate', '2', 't4')"))
    idx = {r[1] for r in (await conn.execute(text("PRAGMA index_list(file_links)"))).all()}
    assert "ix_file_links_model_file_id" in idx


async def test_down_keeps_one_whole_file_link_per_pair_and_up_round_trips(conn):
    await v098.up(conn)
    await conn.execute(text("INSERT INTO file_links (sliced_file_id, model_file_id, target_kind, target_ref, created_at) "
                            "VALUES (1, 2, '3mf_plate', '2', 't3')"))
    await v098.down(conn)
    await v098.down(conn)                                                           # idempotent
    rows = (await conn.execute(text("SELECT sliced_file_id, model_file_id, created_at FROM file_links ORDER BY id"))).all()
    assert [tuple(r) for r in rows] == [(1, 2, "t1"), (1, 3, "t2")]
    await v098.up(conn)
    kinds = (await conn.execute(text("SELECT target_kind FROM file_links"))).scalars().all()
    assert kinds == ["file", "file"]


async def test_the_rebuilt_table_still_cascades_when_a_file_is_deleted(conn):
    await v098.up(conn)
    await conn.execute(text("PRAGMA foreign_keys=ON"))
    await conn.execute(text("DELETE FROM uploaded_files WHERE id = 2"))
    assert (await conn.execute(text("SELECT model_file_id FROM file_links"))).scalars().all() == [3]
    await conn.execute(text("DELETE FROM uploaded_files WHERE id = 1"))
    assert (await conn.execute(text("SELECT COUNT(*) FROM file_links"))).scalar_one() == 0
