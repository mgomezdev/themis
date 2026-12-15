"""App startup/shutdown wiring (app.main.lifespan). Runs the real lifespan with the module-level DB session
factory redirected to a per-test database and the long-running services (queue loop, inventory sync) replaced
by spies, then asserts the singletons end up wired the way the rest of the app assumes."""
import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

import app.main as main
from app.api.websocket import connection_manager
from app.models import Job, JobPrinterConfig, Printer, UploadedFile
from app.services.printer_manager import printer_manager
from app.services.queue_engine import queue_engine

PLACEHOLDER = "Elegoo Centauri Carbon (placeholder)"


@pytest.fixture
def boot(session_factory, tmp_path, monkeypatch):
    """Everything lifespan touches, redirected or spied. Returns the spies; restores the singletons afterwards."""
    monkeypatch.setenv("THEMIS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("THEMIS_LIBRARY_DIR", raising=False)
    monkeypatch.delenv("LAMINUS_SIDECAR_URL", raising=False)

    spies = MagicMock()
    spies.init_db = AsyncMock()
    monkeypatch.setattr(main, "init_db", spies.init_db)
    monkeypatch.setattr(main, "SessionLocal", session_factory)
    monkeypatch.setattr(main, "SlicerService", MagicMock)
    spies.engine_start, spies.engine_stop = AsyncMock(), AsyncMock()
    monkeypatch.setattr(queue_engine, "start", spies.engine_start, raising=False)
    monkeypatch.setattr(queue_engine, "stop", spies.engine_stop, raising=False)
    spies.inventory_configure = MagicMock()
    spies.inventory_start, spies.inventory_stop = AsyncMock(), AsyncMock()
    monkeypatch.setattr(main.inventory_sync_loop, "configure", spies.inventory_configure)
    monkeypatch.setattr(main.inventory_sync_loop, "start", spies.inventory_start)
    monkeypatch.setattr(main.inventory_sync_loop, "stop", spies.inventory_stop)

    from app.plugins.host import plugin_host
    spies.plugin_start, spies.plugin_stop = AsyncMock(), AsyncMock()
    monkeypatch.setattr(plugin_host, "start", spies.plugin_start)
    monkeypatch.setattr(plugin_host, "stop", spies.plugin_stop)

    saved = {k: getattr(printer_manager, k) for k in
             ("_loop", "_on_state_broadcast", "_on_job_complete", "_session_factory")}
    yield spies
    for key, value in saved.items():
        setattr(printer_manager, key, value)
    monkeypatch.undo()             # first, so the patched start/stop don't get written back into the dict we clear next
    queue_engine.__dict__.clear()  # back to the uninitialized shell other tests expect


async def _seed_printer(factory, **fields) -> int:
    async with factory() as s:
        printer = Printer(connection_config={}, printer_type=fields.pop("printer_type", "mock"), **fields)
        s.add(printer)
        await s.commit()
        return printer.id


async def test_startup_wires_the_printer_manager_queue_engine_and_background_services(boot, session_factory, tmp_path):
    library = tmp_path / "data" / "library"
    library.mkdir(parents=True)
    (library / ".legacy_migrated").touch()  # an already-upgraded install: the legacy migration no longer creates folders
    async with main.lifespan(main.app):
        boot.init_db.assert_awaited_once()
        assert (library / "Job Uploads").is_dir()

        assert printer_manager._session_factory is session_factory
        assert printer_manager._on_state_broadcast == connection_manager.broadcast
        assert printer_manager._loop is not None and printer_manager._loop.is_running()

        assert queue_engine._factory is session_factory
        assert queue_engine._mgr is printer_manager
        assert printer_manager._on_job_complete == queue_engine.handle_print_complete
        boot.engine_start.assert_awaited_once()
        boot.inventory_configure.assert_called_once_with(session_factory)
        boot.inventory_start.assert_awaited_once()
        from app.plugins.host import plugin_host
        assert plugin_host._session_factory is session_factory           # the plugin host is wired and started at boot
        boot.plugin_start.assert_awaited_once()
        boot.plugin_stop.assert_not_awaited()
        boot.engine_stop.assert_not_awaited()


async def test_startup_restores_the_plate_gate_and_reconnects_only_enabled_printers(boot, session_factory):
    gated = await _seed_printer(session_factory, name="Gated", enabled=True, awaiting_plate_clear=True)
    idle = await _seed_printer(session_factory, name="Idle", enabled=True)
    disabled = await _seed_printer(session_factory, name="Off", enabled=False, awaiting_plate_clear=True)

    async with main.lifespan(main.app):
        assert printer_manager.is_awaiting_plate_clear(gated) is True   # survives the restart via the DB
        assert printer_manager.is_awaiting_plate_clear(idle) is False
        assert set(printer_manager.get_all_printer_ids()) == {gated, idle}  # disabled printers are not connected
        assert disabled not in printer_manager.get_all_printer_ids()


async def test_shutdown_stops_background_services_and_disconnects_every_printer(boot, session_factory):
    printer_id = await _seed_printer(session_factory, name="P", enabled=True)
    async with main.lifespan(main.app):
        client = printer_manager.get_client(printer_id)
        client.disconnect = MagicMock(wraps=client.disconnect)

    boot.engine_stop.assert_awaited_once()
    boot.inventory_stop.assert_awaited_once()
    boot.plugin_stop.assert_awaited_once()
    client.disconnect.assert_called_once()
    assert printer_manager.get_all_printer_ids() == []


async def test_startup_preserves_printers_regardless_of_manufacturer_or_placeholder_name(boot, session_factory):
    placeholder = await _seed_printer(session_factory, name=PLACEHOLDER, printer_type="elegoo_centauri", enabled=False)
    keep = await _seed_printer(session_factory, name="Real printer", enabled=False)

    async with main.lifespan(main.app):
        pass

    async with session_factory() as s:
        assert [p.id for p in (await s.execute(select(Printer))).scalars()] == [placeholder, keep]


async def test_startup_preserves_a_placeholder_and_its_job_history(boot, session_factory, caplog):
    placeholder = await _seed_printer(session_factory, name=PLACEHOLDER, printer_type="elegoo_centauri", enabled=False)
    async with session_factory() as s:
        f = UploadedFile(original_filename="a.3mf", stored_path="/x/a.3mf", plates=[], uploaded_at="t")
        s.add(f)
        await s.flush()
        job = Job(uploaded_file_id=f.id, plate_number=1, queue_position=1.0, status="queued", created_at="t", updated_at="t")
        s.add(job)
        await s.flush()
        s.add(JobPrinterConfig(job_id=job.id, printer_id=placeholder, print_profile="0.2", filament_type="any", filament_color="any"))
        await s.commit()

    with caplog.at_level(logging.WARNING, logger="app"):
        async with main.lifespan(main.app):
            boot.engine_start.assert_awaited_once()  # startup went on

    async with session_factory() as s:
        assert (await s.get(Printer, placeholder)) is not None
    assert not any("placeholder printer" in r.getMessage() for r in caplog.records)


async def test_an_unreachable_sidecar_only_warns_and_the_catalog_warmup_is_still_scheduled(boot, monkeypatch, caplog):
    monkeypatch.setenv("LAMINUS_SIDECAR_URL", "http://sidecar.invalid:5000")
    monkeypatch.setattr("app.services.providers.laminus.sidecar_client.LaminusSidecarClient.health",
                        MagicMock(side_effect=ConnectionError("no route to host")))
    warm = AsyncMock()
    monkeypatch.setattr("app.services.catalog_service.warm", warm)

    with caplog.at_level(logging.WARNING, logger="app"):
        async with main.lifespan(main.app):
            boot.engine_start.assert_awaited_once()
            await asyncio.sleep(0)  # let the fire-and-forget warm-up task run

    assert any("sidecar.invalid" in r.getMessage() and "not reachable" in r.getMessage() for r in caplog.records)
    warm.assert_awaited_once()


async def test_a_healthy_slicing_provider_is_logged_at_startup_and_the_catalog_warmup_scheduled(boot, monkeypatch, caplog):
    from tests.fake_providers import FakeSlicingProvider
    provider = FakeSlicingProvider(identity="http://laminus.test")
    monkeypatch.setattr("app.services.providers.slicing.get_slicing_provider", lambda: provider)
    warm = AsyncMock()
    monkeypatch.setattr("app.services.catalog_service.warm", warm)

    with caplog.at_level(logging.INFO, logger="app"):
        async with main.lifespan(main.app):
            await asyncio.sleep(0)

    assert any("Laminus sidecar healthy at http://laminus.test" in r.getMessage() for r in caplog.records)
    assert ("health", None) in provider.calls
    warm.assert_awaited_once()


async def test_no_slicing_provider_means_no_health_probe_and_no_warmup(boot, monkeypatch):
    monkeypatch.setattr("app.services.providers.slicing.get_slicing_provider", lambda: None)
    warm = AsyncMock()
    monkeypatch.setattr("app.services.catalog_service.warm", warm)

    async with main.lifespan(main.app):
        await asyncio.sleep(0)

    warm.assert_not_awaited()


async def test_a_plugin_host_that_fails_to_start_does_not_stop_themis_booting(boot, session_factory):
    boot.plugin_start.side_effect = RuntimeError("plugin tables unreadable")
    async with main.lifespan(main.app):
        boot.engine_start.assert_awaited_once()
        boot.inventory_start.assert_awaited_once()


async def test_the_plugin_host_starts_before_the_queue_engine(boot, session_factory):
    """BIZ-260: the Laminus URL is a plugin setting, so the queue must not start slicing before the host has loaded it."""
    order = []
    boot.plugin_start.side_effect = lambda *a, **k: order.append("plugins")
    boot.engine_start.side_effect = lambda *a, **k: order.append("queue")
    async with main.lifespan(main.app):
        pass
    assert order.index("plugins") < order.index("queue")


async def test_a_warmup_still_polling_at_shutdown_is_cancelled_and_the_services_still_stop(boot, monkeypatch):
    monkeypatch.setenv("LAMINUS_SIDECAR_URL", "http://sidecar.invalid:5000")
    monkeypatch.setattr("app.services.providers.laminus.sidecar_client.LaminusSidecarClient.health", MagicMock())
    started, outcome = asyncio.Event(), []

    async def warm():                                    # the real one polls a building sidecar for up to five minutes
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            outcome.append("cancelled")
            raise

    monkeypatch.setattr("app.services.catalog_service.warm", warm)
    async with main.lifespan(main.app):
        await asyncio.wait_for(started.wait(), timeout=1.0)
        (task,) = [t for t in asyncio.all_tasks() if t.get_name() == "catalog-warm"]
        assert not task.done()

    assert outcome == ["cancelled"] and task.cancelled()         # not left running against a closing app
    boot.inventory_stop.assert_awaited_once()                    # and shutdown carried on past it
    boot.engine_stop.assert_awaited_once()
    boot.plugin_stop.assert_awaited_once()


async def test_startup_sweeps_stray_staged_pack_files(boot, session_factory, tmp_path):
    """GH #269: a pack staged by a process that died before its jobs committed is removed at boot; a moved pack is kept."""
    library = tmp_path / "data" / "library"
    packs = tmp_path / "job-history" / "packs"                  # BIZ-441: packs are staged in the job history store
    stray = packs / "_tmp_dead" / "p.3mf"
    kept = packs / "12" / "p.3mf"
    for path in (stray, kept):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"pk")
    library.mkdir(parents=True, exist_ok=True)
    (library / ".legacy_migrated").touch()
    async with main.lifespan(main.app):
        assert not stray.exists() and kept.is_file()
