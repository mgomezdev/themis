"""Isolated real-backend browser harness (BIZ-307); never reads a deployment DB."""
import asyncio
import os
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkdtemp

import uvicorn


async def prepare():
    from app.database import SessionLocal, engine, init_db
    from app.models import PluginConfig
    from app.plugins import registered_plugins
    await init_db()
    # No remote services on boot. The browser enables required plugins via REST.
    async with SessionLocal() as session:
        for manifest in registered_plugins():
            row = await session.get(PluginConfig, manifest.id)
            if row is None:
                session.add(PluginConfig(plugin_id=manifest.id, enabled=False, settings={}, secrets={}, state={}))
            else:
                row.enabled = False
        await session.commit()
    await engine.dispose()


@contextmanager
def scratch_data() -> Iterator[str]:
    """The throwaway data dir. Playwright names it (THEMIS_BROWSER_DATA_DIR) so its reporter can remove it when this process
    is killed before it can (always on Windows): frontend/scripts/leaveNothing.ts."""
    chosen = os.environ.get('THEMIS_BROWSER_DATA_DIR')
    if chosen:
        os.makedirs(chosen)                    # must be new: never adopt, and later delete, a folder that already exists
    data = chosen or mkdtemp(prefix='themis-browser-')
    try:
        yield data
    finally:
        shutil.rmtree(data, ignore_errors=True)


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / 'backend'))
    with scratch_data() as data:
        # Deliberately override inherited deployment paths and credentials.
        os.environ['THEMIS_DATA_DIR'] = data
        os.environ['THEMIS_LIBRARY_DIR'] = str(Path(data) / 'library')
        os.environ['THEMIS_STATIC_DIR'] = str(root / 'frontend' / 'dist')
        os.environ['THEMIS_BOOTSTRAP_KEY'] = 'isolated-browser-test-key'
        os.environ['THEMIS_LOCAL_NETWORKS'] = '127.0.0.0/8'
        asyncio.run(prepare())
        from browser_manyfold_fixture import start
        source_fixture = start()
        try:
            uvicorn.run('app.main:app', host='127.0.0.1', port=18071, log_level='warning')
        finally:
            source_fixture.shutdown()
            source_fixture.server_close()
