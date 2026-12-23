import asyncio
import io
import os
import zipfile
from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

# Before `app` is imported: every file this run writes goes in one temp folder, which the run removes (tests/run_dir.py).
from tests import run_dir  # noqa: E402
run_dir.enter()

# The mock printer plugin is off in production; the suite (and local dev) turn it on before the app modules import.
os.environ.setdefault("THEMIS_MOCK_PRINTERS", "1")

from app.main import app  # noqa: E402
from sqlalchemy import event
from app.database import Base, get_session, _set_sqlite_pragmas
from app.auth import SCOPES
from app.models import ApiKey
from app.services.printer_manager import printer_manager
from app.services.api_key_service import generate_key, hash_key
from tests.response_recorder import recording_hooks


def pytest_configure(config):
    """`THEMIS_RECORD_DURATIONS=<file>` records per-file run times for the shard balancer (tests/sharding.py)."""
    out = os.environ.get("THEMIS_RECORD_DURATIONS")
    if out and getattr(config, "workerinput", None) is None:
        from pathlib import Path
        from tests.sharding import DurationRecorder
        config.pluginmanager.register(DurationRecorder(Path(out).resolve()), "themis-duration-recorder")


def pytest_unconfigure(config):
    left_over = run_dir.leave()
    if left_over:
        print(f"\n{left_over}")


def pytest_collection_modifyitems(config, items):
    """CI runs the suite as N parallel shards (`THEMIS_TEST_SHARD=i/N`, see tests/sharding.py); unset runs everything."""
    spec = os.environ.get("THEMIS_TEST_SHARD")
    if not spec:
        return
    from tests.sharding import split
    kept, dropped = split(items, spec)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = kept

@pytest.fixture(scope="session")
def _schema_template(tmp_path_factory):
    """A migrated-schema SQLite file created once per run; each test gets its own copy (cheap)."""
    import asyncio
    path = tmp_path_factory.mktemp("schema") / "template.db"

    async def build():
        engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
        from app.plugins import load_bundled
        from app.plugins.migrations import run_plugin_migrations
        load_bundled()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            from app.migrations.v081_printer_ownership import up
            await up(conn)
            await run_plugin_migrations(conn)                  # bundled plugins' own tables (e.g. Local inventory's)
        await engine.dispose()

    asyncio.run(build())
    return path


def _bundled_registered() -> bool:
    """True when every bundled plugin's MANIFEST is already the registered one, as `session_factory`'s teardown leaves it:
    `load_bundled()` would change nothing and costs ~8 ms a test (toml parse + UI-schema inspection per plugin)."""
    import sys
    from pathlib import Path
    from app import plugins as registry
    for dotted in registry.BUNDLED_MODULES:
        module = sys.modules.get(dotted)
        if module is None or registry._REGISTRY.get(module.MANIFEST.id) is not module.MANIFEST \
                or module.MANIFEST.id not in registry._UI_REPORTS \
                or registry._ROOTS.get(module.MANIFEST.id) != Path(module.__file__).parent:
            return False
    return True


@pytest_asyncio.fixture
async def session_factory(tmp_path, _schema_template) -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    """Session factory bound to a per-test SQLite FILE (the same DB the `client` fixture serves), set up the
    way production is: the app's connect pragmas (foreign keys ON, busy_timeout) and a separate connection per
    session, so uncommitted writes are isolated and the queue loop can run alongside a request as it does for
    real. (`sqlite+aiosqlite:///:memory:` shares ONE connection between all sessions: a polling reader sees
    and rolls back another session's uncommitted writes, and FKs are off.)
    Use it to seed or inspect rows directly: `async with session_factory() as s: ...`."""
    import shutil
    db_file = tmp_path / "test.db"
    shutil.copyfile(_schema_template, db_file)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    event.listens_for(engine.sync_engine, "connect")(_set_sqlite_pragmas)
    # The plugin host is a process-wide singleton: point it at THIS test's database with a clean in-memory state.
    from app import plugins as plugins_registry
    from app.plugins import load_bundled
    from app.plugins.host import plugin_host
    if not _bundled_registered():
        load_bundled()
    registry_before = dict(plugins_registry._REGISTRY)         # tests may register fake providers; undo that afterwards
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    plugin_host._reset()
    plugin_host.configure(factory)
    printer_manager.set_session_factory(factory)
    from app.eventing.hub import hub as event_hub
    event_hub.configure(factory)                            # core event handlers open sessions on THIS test's database
    from app.services import webhook_service as _wh
    saved_delays, _wh.RETRY_DELAYS_S = _wh.RETRY_DELAYS_S, (0.0, 0.0)     # retries are instant under test
    try:
        yield factory
    finally:
        from app.services import webhook_service
        from app.services.inventory import tasks as inventory_tasks
        try:
            await event_hub.drain(timeout=10)               # best-effort lanes and deliveries must not outlive the test DB
        except Exception:
            pass
        await event_hub.stop()
        _wh.RETRY_DELAYS_S = saved_delays
        await webhook_service.cancel_all()                   # a delivery waiting to retry must not outlive the test DB
        await inventory_tasks.drain()                       # background snapshot/flush tasks must not outlive the test DB
        await plugin_host.stop()
        plugin_host._reset()
        plugins_registry._REGISTRY.clear()
        plugins_registry._REGISTRY.update(registry_before)
        await engine.dispose()


@pytest_asyncio.fixture
async def client(session_factory, request) -> AsyncGenerator[AsyncClient, None]:
    factory = session_factory

    async def override_get_session() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as s:
            yield s

    app.dependency_overrides[get_session] = override_get_session

    try:
        # Seed a full-scope API key so every call site has a credential
        # and every existing call site keeps working unmodified (auth is enforced
        # everywhere now — see Task 5).
        raw, prefix = generate_key()
        async with factory() as _seed:
            _seed.add(ApiKey(
                name="test-fixture", key_prefix=prefix, key_hash=hash_key(raw),
                scopes=sorted(SCOPES), enabled=True, created_at="2026-01-01T00:00:00",
                admin_session=request.node.get_closest_marker("admin_session") is not None,
            ))
            await _seed.commit()

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
            headers={"X-Api-Key": raw},
            event_hooks=recording_hooks(app, request.node.nodeid),   # {} unless THEMIS_RECORD_RESPONSES is set
        ) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _laminus_unconfigured_by_default(request, monkeypatch):
    """The shipped Laminus default URL (http://orca:5000) would make every test "configured". Blank it unless the test opts in
    with `@pytest.mark.shipped_defaults`; tests that exercise precedence set their own values."""
    if request.node.get_closest_marker("shipped_defaults"):
        return
    import dataclasses
    from app.plugins import defaults, host as host_module
    real = defaults.defaults_of

    def fake(plugin_id):
        d = real(plugin_id)
        if plugin_id == "laminus":
            d = dataclasses.replace(d, settings={k: v for k, v in d.settings.items() if k != "url"})
        return d

    monkeypatch.setattr(defaults, "defaults_of", fake)
    monkeypatch.setattr(host_module, "defaults_of", fake)


@pytest_asyncio.fixture(autouse=True)
async def _settle_queue_engines(monkeypatch):
    """A test that makes a QueueEngine claim work leaves slice / upload / notification tasks in flight. The engine keeps
    them referenced (QueueEngine._spawn) and itself outlives the test (`completion_events.bind_engine`), so a task left
    pending here would be torn down later, in the middle of some other test's database call. Cancel and await them
    while this test's event loop is still running."""
    from app.services.queue_engine import QueueEngine
    built: list[QueueEngine] = []
    real_init = QueueEngine.__init__

    def recording_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        built.append(self)

    monkeypatch.setattr(QueueEngine, "__init__", recording_init)
    yield
    for engine in built:
        if "_job_tasks" in engine.__dict__:              # the lifespan tests reset the singleton to an empty shell
            names = sorted(t.get_name() for t in engine._job_tasks if not t.done())
            try:
                await asyncio.wait_for(engine.cancel_job_tasks(), timeout=10)
            except asyncio.TimeoutError:                 # a task that swallows cancellation would otherwise hang the run, unnamed
                pytest.fail(f"queue engine tasks did not stop when cancelled: {names}")


@pytest.fixture(autouse=True)
def _job_history_per_test(tmp_path, monkeypatch):
    """BIZ-441: each test gets its own job history store (it lives under the data dir, which tests share otherwise)."""
    root = tmp_path / "job-history"

    def per_test():
        root.mkdir(parents=True, exist_ok=True)
        return root
    monkeypatch.setattr("app.config.get_job_history_dir", per_test)


_DRY_RUN_RESULTS: dict[str, dict] = {}


@pytest.fixture(autouse=True)
def _memoized_plugin_dry_run(request, monkeypatch):
    """`installer.dry_run` imports the staged package in a fresh interpreter (~0.35 s). Its result is a function of the package's
    bytes (Themis's own code is fixed for the run), and many tests install byte-identical archives: replay a successful result
    for the same bytes instead of starting another interpreter. A package seen for the first time, and every failure, runs the
    real subprocess, and tests of the import check itself are marked `real_dry_run` and always start the interpreter (a
    replayed result would hide an in-process import or a `sys.path` leak)."""
    if request.node.get_closest_marker("real_dry_run") is not None:
        return
    import hashlib
    from app.plugins import installer
    real = installer.dry_run

    def memoized(root, t):
        digest = hashlib.sha256(f"{t.module}:{t.attr}".encode())
        for f in sorted(p for p in root.rglob("*") if p.is_file()):
            digest.update(str(f.relative_to(root)).encode() + b"\0" + f.read_bytes() + b"\0")
        key = digest.hexdigest()
        if key in _DRY_RUN_RESULTS:
            (root.parent / "scratch").mkdir(exist_ok=True)                 # what the real one leaves for cleanup to remove
            return dict(_DRY_RUN_RESULTS[key])
        info = real(root, t)
        _DRY_RUN_RESULTS[key] = dict(info)
        return info

    monkeypatch.setattr(installer, "dry_run", memoized)


@pytest.fixture(autouse=True)
def _cheap_password_hashing(request, monkeypatch):
    """Production PBKDF2 rounds cost ~45 ms per hash. `verify_password` reads the round count from the stored hash, so fewer
    rounds under test change no behaviour; `tests/services/test_password.py` (marked `production_password_rounds`) pins the
    real count."""
    if request.node.get_closest_marker("production_password_rounds") is None:
        from app.services import password
        monkeypatch.setattr(password, "_ITERATIONS", 1_000)


@pytest.fixture(autouse=True)
def _reset_power_budget():
    """BIZ-412: the heating slots are process-global; a slot one test took must not block another test's start."""
    from app.services import power_budget
    power_budget.reset()
    yield
    power_budget.reset()


@pytest_asyncio.fixture(autouse=True)
async def _reset_login_throttle():
    """Failed-login throttle is process-global; don't let one test's failures leak into another."""
    from app.services import login_throttle
    login_throttle.reset()
    yield
    login_throttle.reset()


@pytest_asyncio.fixture(autouse=True)
async def _isolate_printer_manager():
    """The module-level printer_manager singleton outlives every test, and printer ids collide
    (each test's in-memory DB starts at id 1). Routes call printer_manager.connect_printer(), which
    would start a REAL vendor client (threads + LAN connection attempts) and leak it into later tests.
    Register clients without connecting them, and reset the singleton around every test."""
    def _clear():
        from app.services.printer_topology import _locks
        _locks.clear()
        printer_manager._on_state_broadcast = None
        printer_manager._clients.clear()
        printer_manager._printer_plugin.clear()
        printer_manager._awaiting_plate_clear.clear()
        printer_manager._unconfigured.clear()
        printer_manager._topology_invalid.clear()
        printer_manager._topology_validated.clear()

    _clear()
    printer_manager.connect_printer = lambda printer_id, client: printer_manager.register_client(printer_id, client)  # type: ignore[method-assign]
    try:
        yield
    finally:
        printer_manager.__dict__.pop("connect_printer", None)
        _clear()


@pytest.fixture
def scheduled_tests() -> list[int]:
    """Printer ids whose background connection test (`printer_setup.schedule`) was requested during the test."""
    return []


@pytest_asyncio.fixture(autouse=True)
async def _no_auto_test(request, monkeypatch, scheduled_tests):
    """Creating or re-configuring a printer schedules a background connection test (BIZ-369). Record the request instead of
    running it, unless the test opts in with `@pytest.mark.auto_test` (then await `printer_setup.drain()`)."""
    from app.services import printer_setup
    printer_setup._reset()
    if not request.node.get_closest_marker("auto_test"):
        monkeypatch.setattr(printer_setup, "schedule", lambda printer_id, session_factory: scheduled_tests.append(printer_id))
    yield
    await printer_setup.drain()
    printer_setup._reset()


# ---------------------------------------------------------------------------
# Shared factories for API tests (previously copy-pasted per test file)
# ---------------------------------------------------------------------------

def slice_info_xml(plates=((1, 60, 5.0),)) -> str:
    """`Metadata/slice_info.config` in the real OrcaSlicer/Bambu layout (XML), for (index, seconds, grams) plates.
    Mirrors a sliced project written by Orca: header, then per-plate metadata + objects + one <filament> per slot."""
    body = "".join(
        f'  <plate>\n    <metadata key="index" value="{n}"/>\n    <metadata key="printer_model_id" value="C12"/>\n'
        f'    <metadata key="nozzle_diameters" value="0.4"/>\n    <metadata key="timelapse_type" value="0"/>\n'
        f'    <metadata key="prediction" value="{secs}"/>\n    <metadata key="weight" value="{grams}"/>\n'
        f'    <metadata key="outside" value="false"/>\n    <metadata key="support_used" value="false"/>\n'
        f'    <metadata key="label_object_enabled" value="true"/>\n'
        f'    <object identify_id="1" name="Cube" skipped="false"/>\n'
        f'    <filament id="1" tray_info_idx="GFL99" type="PLA" color="#FFFFFF" used_m="1.0" used_g="{grams}"/>\n'
        f'  </plate>\n' for n, secs, grams in plates)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <header>\n'
            '    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
            '    <header_item key="X-BBL-Client-Version" value=""/>\n  </header>\n' + body + '</config>\n')


def make_sliced_archive(plates=((1, 4.0, 10), (2, 7.5, 20)), slice_info: bool = False) -> bytes:
    """A Bambu-style sliced archive (.gcode.3mf, BIZ-190): `Metadata/plate_N.gcode` per (plate, grams, minutes), a
    thumbnail for plate 1 and — with `slice_info` — a `Metadata/slice_info.config` carrying the same estimates. Deflated
    like real archives; fixed zip timestamps so the content hash is stable."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        def put(name, data):
            zf.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data, compress_type=zipfile.ZIP_DEFLATED)
        for num, grams, mins in plates:
            put(f"Metadata/plate_{num}.gcode",
                f"; filament used [g] = {grams}\n; estimated printing time (normal mode) = {mins}m 0s\nG28\n")
        put("Metadata/plate_1.png", b"\x89PNG-archive")
        if slice_info:
            put("Metadata/slice_info.config", slice_info_xml([(n, m * 60, g) for n, g, m in plates]))
    return buf.getvalue()


def make_3mf_bytes() -> bytes:
    """Smallest 3MF the upload route accepts: one plate with a 60s / 5g estimate and a thumbnail."""
    # Entries carry a FIXED timestamp: zipfile stamps "now" (2-second resolution) by default, so two
    # calls straddling a clock tick produced different bytes -> different content hashes -> the upload
    # route stored the second copy as "m (2).3mf" instead of deduplicating (an intermittent test failure).
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in (
            ("Metadata/slice_info.config", slice_info_xml([(1, 60, 5.0)])),
            ("Metadata/plate_1.png", b"\x89PNG"),
        ):
            zf.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data)
    return buf.getvalue()


@pytest.fixture
def make_3mf():
    return make_3mf_bytes


@pytest_asyncio.fixture
async def upload_3mf(client, tmp_path):
    """`await upload_3mf(filename="m.3mf", data=None)` -> uploaded file id (library dirs point at tmp_path)."""
    async def _upload(filename: str = "m.3mf", data: bytes | None = None) -> int:
        with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
             patch("app.config.get_filecache_dir", return_value=tmp_path / "filecache"):
            (tmp_path / "library").mkdir(exist_ok=True)
            (tmp_path / "filecache").mkdir(exist_ok=True)
            resp = await client.post(
                "/api/v1/files/upload",
                files={"file": (filename, data if data is not None else make_3mf_bytes(), "application/octet-stream")},
            )
        assert resp.status_code in (200, 201), resp.text
        return resp.json()["id"]
    return _upload


@pytest_asyncio.fixture
async def model_uuid_of(client):
    """`await model_uuid_of(printer_id)` -> the registry model UUID of that printer (what a model target is keyed by, BIZ-294)."""
    async def _uuid(printer_id: int) -> str:
        return (await client.get(f"/api/v1/printers/{printer_id}")).json()["model_uuid"]
    return _uuid


@pytest_asyncio.fixture
async def create_printer(client, session_factory):
    """`await create_printer(**overrides)` -> printer id (a Bambu with an active OrcaSlicer preset, on its own IP). It is marked
    configured as a passed connection test would (BIZ-369) unless `configured=False` is given."""
    seq = iter(range(1, 10_000))

    async def _create(configured: bool = True, **overrides) -> int:
        from app.models import Printer
        body = {
            "name": "P1S", "printer_type": "bambu",
            "connection_config": {"ip_address": f"192.0.2.{next(seq)}"},
            "orca_printer_profiles": ["Bambu Lab P1S 0.4"],
            "machine_profile_override": "Bambu Lab P1S 0.4",
        }
        body.update(overrides)
        resp = await client.post("/api/v1/printers", json=body)
        assert resp.status_code == 201, resp.text
        printer_id = resp.json()["id"]
        if configured:
            async with session_factory() as s:
                from tests.fake_topology import declared_topology
                row = await s.get(Printer, printer_id)
                row.configured = True
                row.topology = declared_topology(row.loaded_filaments)
                await s.commit()
            printer_manager.set_configured(printer_id, True)
            printer_manager._topology_validated.add(printer_id)
        return printer_id
    return _create


@pytest_asyncio.fixture
async def create_job(client, upload_3mf, create_printer):
    """`await create_job(file_id=None, printer_id=None, order_id=None, **config_overrides)` -> job id.
    Uploads a file / creates a printer when not given. The queue engine is patched out (no wake side effects)."""
    async def _create(file_id: int | None = None, printer_id: int | None = None, order_id: int | None = None,
                      **config_overrides) -> int:
        file_id = file_id if file_id is not None else await upload_3mf()
        printer_id = printer_id if printer_id is not None else await create_printer()
        config = {
            "printer_id": printer_id, "print_profile": "0.20mm",
        }
        config.update(config_overrides)
        body = {"uploaded_file_id": file_id, "plate_number": 1, "printer_configs": [config]}
        if order_id is not None:
            body["order_id"] = order_id
        with patch("app.api.routes.jobs.queue_engine"):
            resp = await client.post("/api/v1/jobs", json=body)
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]
    return _create


@pytest.fixture
def spoolman_upstream():
    """Point every httpx client the Spoolman service opens at a fake upstream.

    `up.handler = fn(request) -> httpx.Response` (or raise an httpx error) overrides the default,
    which is the real `tests/spoolman_mock.py` ASGI app. `up.requests` records what the service sent.
    Real httpx machinery runs either way, so URL building, headers and HTTP-status errors are genuine.
    """
    import httpx
    from types import SimpleNamespace
    from tests import spoolman_mock

    real_client = httpx.AsyncClient
    up = SimpleNamespace(handler=None, requests=[])

    async def _record(request: httpx.Request) -> None:  # AsyncClient event hooks must be coroutines
        up.requests.append(request)

    def _factory(*args, **kwargs):
        transport = httpx.MockTransport(up.handler) if up.handler else httpx.ASGITransport(app=spoolman_mock.app)
        kwargs.pop("transport", None)
        hooks = kwargs.pop("event_hooks", {}) or {}
        hooks = {**hooks, "request": [*hooks.get("request", []), _record]}
        return real_client(*args, transport=transport, event_hooks=hooks, **kwargs)

    with patch("app.plugins.spoolman.client.httpx.AsyncClient", _factory):
        yield up


@pytest.fixture(autouse=True)
def _restore_spoolman_mock_state():
    """tests/spoolman_mock.py keeps module-level state that write endpoints mutate; no test may leak it to the next one."""
    import copy
    from tests import spoolman_mock
    state = {k: v for k, v in vars(spoolman_mock).items() if k.startswith("_") and not k.startswith("__") and isinstance(v, (list, dict))}
    saved = {k: copy.deepcopy(v) for k, v in state.items()}
    yield
    for k, v in state.items():                      # every module-level list/dict, so a new global cannot leak either
        v.clear()
        v.update(saved[k]) if isinstance(v, dict) else v.extend(saved[k])


@pytest.fixture(autouse=True)
def _reset_slice_cache_fingerprints():
    """slice_cache memoises sidecar fingerprints in a module dict; never let one test's answer leak into another."""
    from app.services import slice_cache
    slice_cache._fingerprints.clear()
    yield
    slice_cache._fingerprints.clear()


@pytest.fixture(autouse=True)
def _reset_catalog_service_state():
    """catalog_service keeps the catalog cache, health memo and pending remap in module globals that outlive a
    test; restore them so a test that warms the cache (or parks a remap) cannot leak into the next one."""
    from app.services import catalog_service
    names = ("_catalog", "_catalog_bytes", "_catalog_fetched_at", "_pending_sync", "_health_memo", "_health_memo_at")
    saved = {n: getattr(catalog_service, n) for n in names}
    yield
    for n, v in saved.items():
        setattr(catalog_service, n, v)



@pytest.fixture(autouse=True)
def _fresh_camera_hub():
    """The camera hub is a process-wide singleton (shared streams, snapshot cache keyed by printer id, and ids repeat
    from 1 in every test's fresh DB) — give each test a clean one."""
    from app.services import camera_hub
    camera_hub.hub = camera_hub.CameraHub()
    yield


@pytest.fixture
async def fixed_groups(session_factory):
    """New print groups pack at generate ("fixed") for the tests of that path: the shipped default is "pool" (each printer packs its
    own plate at claim time), under which generate queues no jobs. Use via `pytestmark = pytest.mark.usefixtures("fixed_groups")`."""
    from app.models import QueueConfig
    async with session_factory() as s:
        cfg = await s.get(QueueConfig, 1)
        if cfg is None:
            cfg = QueueConfig(id=1, check_interval_minutes=5)
            s.add(cfg)
        cfg.default_group_strategy = "fixed"
        await s.commit()
