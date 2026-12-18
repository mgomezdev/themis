import pytest

from app import plugins
from app.plugins.host import PluginHost
from tests.plugins.dummy_plugin import DummyProvider


@pytest.fixture(autouse=True)
def _isolated_registry():
    saved, saved_reports = dict(plugins._REGISTRY), dict(plugins._UI_REPORTS)
    plugins._REGISTRY.clear()
    DummyProvider.instances.clear()
    yield
    plugins._REGISTRY.clear()
    plugins._REGISTRY.update(saved)
    plugins._UI_REPORTS.clear()
    plugins._UI_REPORTS.update(saved_reports)


@pytest.fixture(autouse=True)
def _fresh_load_report(monkeypatch):
    """`installer.commit` reads which version this process runs from the loader's report: never let one test's load leak
    into the next (GH #247)."""
    from app.plugins import loader
    monkeypatch.setattr(loader, "last_report", loader.LoadReport())


@pytest.fixture
async def migrated(tmp_path):
    """A connection to the v032 fixture with every migration applied (the plugin-era migrations' tests run on it)."""
    from sqlalchemy.ext.asyncio import create_async_engine
    from tests.v032_fixture import v032_db_at
    engine = create_async_engine(f"sqlite+aiosqlite:///{await v032_db_at(tmp_path / 'v032.db')}")
    conn = await engine.connect()
    yield conn
    await conn.close()
    await engine.dispose()


@pytest.fixture
def host(session_factory):
    h = PluginHost()
    h.configure(session_factory)
    return h
