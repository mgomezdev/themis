"""v098: a customer's email is optional (BIZ-423). A customer needs email or phone, and name or company; the API enforces that.

`customers.email` was `NOT NULL UNIQUE`. SQLite can't drop a column constraint in place, and rebuilding the table is unsafe: `DROP TABLE
customers` deletes every row first, which fires `ON DELETE SET NULL` on `projects.customer_id` and `ON DELETE CASCADE` on
`api_keys.customer_id` (see v054). So, as v054 does, only the stored CREATE statement is rewritten: the `email` column loses `NOT NULL`
and keeps `UNIQUE` (SQLite lets any number of rows hold NULL in a unique column). Rows, indexes and child rows stay put. Idempotent.
`down()` is a no-op: putting `NOT NULL` back would break rows saved without an email."""
from __future__ import annotations

import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 98
name = "customer_optional_email"
reshapes_schema = True

# The email column definition up to the end of its constraints (next top-level comma or the closing parenthesis).
_EMAIL_COLUMN = re.compile(r'(?P<col>(?<![\w"])"?email"?\s+VARCHAR(?:\s*\(\s*\d+\s*\))?)(?P<rest>[^,)]*)', re.IGNORECASE)
_NOT_NULL = re.compile(r"\s+NOT\s+NULL", re.IGNORECASE)


def _rewrite(ddl: str) -> str | None:
    """The `customers` DDL with `email` nullable, or None when it already is."""
    m = _EMAIL_COLUMN.search(ddl)
    if m is None:
        raise RuntimeError("customers DDL has no 'email VARCHAR' column; not rewriting it")
    rest = m.group("rest")
    if not _NOT_NULL.search(rest):
        return None
    return ddl[: m.start("rest")] + _NOT_NULL.sub("", rest) + ddl[m.end("rest"):]


async def up(conn: AsyncConnection) -> None:
    row = (await conn.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name='customers'"))).first()
    if row is None:
        return
    ddl = _rewrite(row[0] or "")
    if ddl is None:
        return
    cookie = (await conn.execute(text("PRAGMA schema_version"))).scalar_one()
    await conn.execute(text("PRAGMA writable_schema=ON"))
    try:
        await conn.execute(text("UPDATE sqlite_master SET sql = :sql WHERE type = 'table' AND name = 'customers'"), {"sql": ddl})
    finally:
        await conn.execute(text("PRAGMA writable_schema=OFF"))
    await conn.execute(text(f"PRAGMA schema_version = {int(cookie) + 1}"))
    check = (await conn.execute(text("PRAGMA integrity_check"))).scalars().all()
    if check != ["ok"]:
        raise RuntimeError(f"customers schema rewrite failed the integrity check: {check[:3]}")
    notnull = {r[1]: r[3] for r in (await conn.execute(text("PRAGMA table_info(customers)"))).fetchall()}
    if notnull.get("email"):
        raise RuntimeError("this SQLite refuses to rewrite its schema (writable_schema is disabled); customers.email is still required")


async def down(conn: AsyncConnection) -> None:
    return None
