"""v094 (BIZ-412): staggered starts under a power budget.

* `queue_config.max_heating_printers` — at most this many printers in their heat-up phase at once (0 = no limit).
* `queue_config.max_heating_watts` — or at most this many watts of heaters at once (0 = no limit).
* `queue_config.heating_timeout_minutes` — a printer leaves the heat-up phase after this long even if its bed never
  reports reaching target.
* `printers.heat_watts` — the printer's heat-up draw estimate (NULL = the default estimate).
* `printers.power_circuit` — a label; the limits apply per circuit (NULL = the shared default circuit).
Idempotent."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 94
name = "power_budget"

_COLUMNS = (
    ("queue_config", "max_heating_printers", "INTEGER NOT NULL DEFAULT 0"),
    ("queue_config", "max_heating_watts", "INTEGER NOT NULL DEFAULT 0"),
    ("queue_config", "heating_timeout_minutes", "INTEGER NOT NULL DEFAULT 15"),
    ("printers", "heat_watts", "INTEGER"),
    ("printers", "power_circuit", "VARCHAR(40)"),
)


async def _cols(conn: AsyncConnection, table: str) -> set[str]:
    return {r[1] for r in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    for table, col, ddl in _COLUMNS:
        if col not in await _cols(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


async def down(conn: AsyncConnection) -> None:
    for table, col, _ in _COLUMNS:
        if col in await _cols(conn, table):
            await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {col}"))
