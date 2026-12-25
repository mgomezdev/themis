"""v105: "hold on warning", on by default. `projects.hold_on_warning`; `jobs.hold_on_warning` is the job's own choice
(NULL = follow its project, or on without one); `warning_held` marks a sliced job waiting for the operator."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 105
name = "hold_on_warning"

_COLUMNS = (("jobs", "hold_on_warning", "BOOLEAN"), ("jobs", "warning_held", "BOOLEAN NOT NULL DEFAULT 0"),
            ("projects", "hold_on_warning", "BOOLEAN NOT NULL DEFAULT 1"))


async def _has_column(conn: AsyncConnection, table: str, column: str) -> bool:
    return any(r[1] == column for r in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall())


async def up(conn: AsyncConnection) -> None:
    for table, column, ddl in _COLUMNS:
        if not await _has_column(conn, table, column):
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))


async def down(conn: AsyncConnection) -> None:
    for table, column, _ in _COLUMNS:
        if await _has_column(conn, table, column):
            await conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
