"""Migration test fixtures: rollback to an explicit schema version, and a fresh database at head built once per process."""
import atexit
import shutil
import tempfile
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations.runner import rollback_last, run_migrations



def _scratch_dir() -> Path:
    """A per-process temp dir for cached DBs, removed when the worker exits."""
    d = tempfile.mkdtemp(prefix="themis-fresh-")
    atexit.register(shutil.rmtree, d, True)
    return Path(d)

async def rollback_to(conn, version):
    while (await conn.execute(text("SELECT max(version) FROM schema_migrations"))).scalar() > version:
        await rollback_last(conn)


_FRESH: Path | None = None


async def fresh_db_at_head(path: Path) -> Path:
    """An empty database with every migration applied, copied to `path` (built once per process: same result, no rebuild)."""
    global _FRESH
    if _FRESH is None:
        built = _scratch_dir() / "head.db"
        engine = create_async_engine(f"sqlite+aiosqlite:///{built}")
        try:
            async with engine.begin() as conn:
                await run_migrations(conn)
        finally:
            await engine.dispose()
        _FRESH = built
    shutil.copyfile(_FRESH, path)
    return Path(path)
