import os
from pathlib import Path
from collections.abc import AsyncGenerator
from typing import Any, cast
from sqlalchemy import Result, event, text
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy import Integer
from sqlalchemy.orm import DeclarativeBase

from .ids import CustomerId, FileId, GroupId, JobId, OrderId, PartId, PaymentId, PrinterId, ProjectId, ProjectItemId, SlicedVersionId, TagId
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.pool import ConnectionPoolEntry

# Docker sets THEMIS_DATA_DIR=/data; locally fall back to <repo-root>/data
_default_data_dir = Path(__file__).resolve().parent.parent.parent / "data"
_data_dir = os.environ.get("THEMIS_DATA_DIR", str(_default_data_dir))
Path(_data_dir).mkdir(parents=True, exist_ok=True)
DB_PATH = Path(_data_dir) / "themis.db"
DATABASE_URL = f"sqlite+aiosqlite:///{DB_PATH}"

engine = create_async_engine(DATABASE_URL, echo=False)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@event.listens_for(engine.sync_engine, "connect")
def _set_sqlite_pragmas(dbapi_conn: DBAPIConnection, _: ConnectionPoolEntry) -> None:
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    # Without this, a writer that finds the DB locked (e.g. the queue loop and a
    # request handler committing at the same instant) fails immediately with
    # "database is locked" instead of waiting for the other transaction to finish.
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


class Base(DeclarativeBase):
    # Typed row IDs (`app/ids.py`) are `NewType`s over int: map them to the same INTEGER column a bare `int` gets.
    type_annotation_map = {
        PrinterId: Integer, JobId: Integer, ProjectId: Integer, FileId: Integer, OrderId: Integer, CustomerId: Integer,
        GroupId: Integer, ProjectItemId: Integer, SlicedVersionId: Integer, PaymentId: Integer, TagId: Integer, PartId: Integer,
    }


def rows_affected(result: Result[Any]) -> int:
    """`.rowcount` of an UPDATE/DELETE result (typed `Result` lacks it; the runtime object is a `CursorResult`)."""
    return cast("CursorResult[Any]", result).rowcount


def last_insert_id(result: Result[Any]) -> int:
    """`.lastrowid` of an INSERT result (typed `Result` lacks it; the runtime object is a `CursorResult`)."""
    return cast("CursorResult[Any]", result).lastrowid


async def init_db() -> None:
    from .migrations.runner import run_migrations
    async with engine.begin() as conn:
        await conn.execute(text("PRAGMA journal_mode=WAL"))
        await run_migrations(conn)
    # Plugin-owned tables: a separate transaction after core has committed, and fully contained — a broken
    # plugin (import error, failing migration) is reported to the plugin host, never fatal.
    import logging
    try:
        from .plugins import load_bundled
        from .plugins.migrations import run_plugin_migrations
        load_bundled()
        async with engine.begin() as conn:
            await run_plugin_migrations(conn)
    except Exception:
        logging.getLogger("app").exception("Plugin migrations could not run; continuing without them")


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session
