"""Normalise stored values that no write path validated, so response fields can be typed with a closed set (type-safety Y6).

* `printer_alarms.severity`: a printer plugin reports it and it was stored as sent. Mapped by `normalize_severity` (the same function
  `Alarm` uses: synonyms such as critical -> fatal, warn -> warning; an unknown value fails safe to `fatal`, never `info`).
* `projects.order_type`, `orders.order_type`: request bodies took any string. Not customer/internal -> `internal`
  (every behaviour keys on `== 'customer'`, so such a row already acted as internal).
* `maintenance_triggers.unit`: a calendar trigger's unit. Not hours/days/weeks/months -> `days` for a calendar trigger (what
  `maintenance_service` already computed for an unknown unit), NULL for any other trigger type (the unit means nothing there).

Data only; irreversible by design (the original out-of-set text is not kept), so `down` is a no-op."""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 86
name = "normalize_open_strings"
data_only = True        # changes rows, not schema (tests/test_migrations.py skips such a migration when it looks for a schema rollback)


async def _has(conn: AsyncConnection, table: str, column: str) -> bool:
    return column in {r[1] for r in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    if await _has(conn, "printer_alarms", "severity"):
        from ..services.abstract_printer_client import normalize_severity
        stored = [r[0] for r in (await conn.execute(text("SELECT DISTINCT severity FROM printer_alarms"))).fetchall()]
        for old in stored:
            new = normalize_severity(old)
            if new == old:
                continue
            if old is None:
                await conn.execute(text("UPDATE printer_alarms SET severity = :n WHERE severity IS NULL"), {"n": new})
            else:
                await conn.execute(text("UPDATE printer_alarms SET severity = :n WHERE severity = :o"), {"n": new, "o": old})
    for table in ("projects", "orders"):
        if await _has(conn, table, "order_type"):
            await conn.execute(text(f"UPDATE {table} SET order_type = 'internal' "
                                    "WHERE order_type IS NULL OR order_type NOT IN ('customer', 'internal')"))
    if await _has(conn, "maintenance_triggers", "unit"):
        bad = "unit IS NOT NULL AND unit NOT IN ('hours', 'days', 'weeks', 'months')"
        await conn.execute(text(f"UPDATE maintenance_triggers SET unit = 'days' WHERE trigger_type = 'calendar' AND {bad}"))
        await conn.execute(text(f"UPDATE maintenance_triggers SET unit = NULL WHERE trigger_type != 'calendar' AND {bad}"))


async def down(conn: AsyncConnection) -> None:
    return None
