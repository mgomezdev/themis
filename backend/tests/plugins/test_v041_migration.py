"""v041 adds the conflict-guard columns to `inventory_pending_writes` (BIZ-198): idempotent, reversible, ORM-compatible."""
from sqlalchemy import text

from app.migrations import v041_pending_write_conflict


async def _cols(conn) -> set[str]:
    return {r[1] for r in (await conn.execute(text("PRAGMA table_info(inventory_pending_writes)"))).fetchall()}


async def test_adds_the_columns_and_existing_rows_keep_null_so_they_skip_the_check(migrated):
    assert {"pre_weight_g", "conflict_current_g"} <= await _cols(migrated)
    await migrated.execute(text("INSERT INTO inventory_pending_writes (provider, spool_ref, target_g, source, created_at, status) "
                                "VALUES ('spoolman', '1', 5, 'queue', 't', 'pending')"))
    row = (await migrated.execute(text("SELECT pre_weight_g, conflict_current_g FROM inventory_pending_writes"))).one()
    assert tuple(row) == (None, None)


async def test_idempotent_down_removes_them_and_up_reapplies(migrated):
    await v041_pending_write_conflict.up(migrated)
    await v041_pending_write_conflict.down(migrated)
    assert not {"pre_weight_g", "conflict_current_g"} & await _cols(migrated)
    await v041_pending_write_conflict.up(migrated)
    assert {"pre_weight_g", "conflict_current_g"} <= await _cols(migrated)
