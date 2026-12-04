"""Fleet-wide waiver thresholds: queue_config.waiver_flag_at / waiver_stop_at (0 = off) — the flag / stop limits for every
printer that sets none of its own (`printers.waiver_flag_at` / `waiver_stop_at`, 0 = use the fleet's) — and
queue_config.default_group_strategy ("pool"): how a new print group packs. Existing groups keep theirs. Idempotent."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 73
name = "fleet_waiver_thresholds"

_COLUMNS = {"waiver_flag_at": "INTEGER NOT NULL DEFAULT 0", "waiver_stop_at": "INTEGER NOT NULL DEFAULT 0",
            "default_group_strategy": "VARCHAR(20) NOT NULL DEFAULT 'pool'"}


async def up(conn: AsyncConnection) -> None:
    have = {r[1] for r in (await conn.execute(text("PRAGMA table_info(queue_config)"))).fetchall()}
    for col, ddl in _COLUMNS.items():
        if col not in have:
            await conn.execute(text(f"ALTER TABLE queue_config ADD COLUMN {col} {ddl}"))


async def down(conn: AsyncConnection) -> None:
    have = {r[1] for r in (await conn.execute(text("PRAGMA table_info(queue_config)"))).fetchall()}
    for col in _COLUMNS:
        if col in have:
            await conn.execute(text(f"ALTER TABLE queue_config DROP COLUMN {col}"))
