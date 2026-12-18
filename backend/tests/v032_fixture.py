"""A deterministic v032 database for migration tests (BIZ-204).

`await build_v032_fixture_db(path)` returns a SQLite file at schema v032 (v033+ not applied) seeded with everything the
Spoolman -> plugin migration must carry over: a configured Spoolman, slots with `spoolman_spool_id`, `filament_id`
on every table that has one (including `orders.parts[]` JSON), the low-stock default/overrides/alerted set, and
API keys holding `spoolman:*` / `settings:write` (staff key, admin session, browser device key — the last two are
scope *snapshots*). `FIXTURE_FACTS` states what was seeded so tests assert against it, not magic numbers."""
from __future__ import annotations

import json
import atexit
import shutil
import tempfile
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations import v033_slice_cache, v036_inventory_refs, v052_model_slicer_profiles, v053_filament_tuple, v057_printer_slicing_defaults, v059_project_groups, v060_print_results, v061_project_item_kinds, v062_part_waivers, v063_pools, v064_part_sizes, v065_unmatched_filaments, v066_attempt_inventory, v067_printer_configured
from app.migrations.runner import _CREATE_TABLE, _MIGRATIONS
from app.migrations import v085_plate_closeout, v082_printer_topology, v069_job_bed_requirement, v070_target_intent, v071_slicer_sends

# Tables v001's create_all builds from today's models that v032 did not have (later phases add theirs here).
_POST_V032_TABLES = ("plugin_configs", "extension_slots", "plugin_schema_versions", "inventory_config",
                     "job_spool_snapshots", "inventory_pending_writes", "inventory_spool_status", "inventory_cache")
NOW = "2026-01-01T00:00:00"
V032_SCOPES = ["jobs:read", "jobs:write", "settings:read", "settings:write", "spoolman:read", "spoolman:write"]
_SLOTS = [
    {"slot": 0, "tool_index": 0, "type": "PLA", "color": "FFFFFF", "spoolman_spool_id": 1},
    {"slot": 1, "tool_index": 1, "type": "PETG", "color": "000000", "spoolman_spool_id": 2},
    {"slot": 2, "tool_index": 2, "type": "PLA", "color": "FF0000", "spoolman_spool_id": None},
]
FIXTURE_FACTS = {
    "spoolman": {"enabled": True, "url": "http://spoolman.fixture:7912", "api_key": "fixture-key",
                 "sync_interval_minutes": 10, "low_stock_default_g": 150.0,
                 "low_stock_overrides": {"1": 50.0, "2": 0.0}, "low_stock_alerted": [2, 7]},
    "slot_spool_ids": [1, 2, None],
    "filament_id_by_table": {"job_printer_configs": 1, "job_model_targets": 2, "project_items": 1},
    "order_parts": [{"name": "M3 magnet", "quantity": 4, "filament_id": 1}, {"name": "Brass insert", "quantity": 8}],
    "api_keys": {"Staff integration": V032_SCOPES, "Admin session": V032_SCOPES, "Browser device": V032_SCOPES,
                 "Read-only key": ["jobs:read"]},
}



def _scratch_dir() -> Path:
    """A per-process temp dir for cached DBs, removed when the worker exits."""
    d = tempfile.mkdtemp(prefix="themis-v032-")
    atexit.register(shutil.rmtree, d, True)
    return Path(d)

async def _seed(conn) -> None:
    async def run(sql: str, **params) -> None:
        await conn.execute(text(sql), params)

    sp = FIXTURE_FACTS["spoolman"]
    await run("INSERT INTO spoolman_config (id, enabled, url, api_key, sync_interval_minutes, last_sync_at, last_attempt_at,"
              " low_stock_default_g, low_stock_overrides, low_stock_alerted) VALUES (1, 1, :url, :key, :iv, :t, :t, :d, :o, :a)",
              url=sp["url"], key=sp["api_key"], iv=sp["sync_interval_minutes"], t=NOW, d=sp["low_stock_default_g"],
              o=json.dumps(sp["low_stock_overrides"]), a=json.dumps(sp["low_stock_alerted"]))
    await run("INSERT INTO printers (id, name, printer_type, connection_config, loaded_filaments, current_orca_printer_profile,"
              " awaiting_plate_clear, orca_printer_profiles, enabled, queue_on, no_snapshots_while_idle, bed_x_mm, bed_y_mm,"
              " lifetime_job_count, lifetime_print_seconds)"
              " VALUES (1, 'Fixture P1', 'bambu', '{}', :slots, 'Bambu Lab X1C 0.4 nozzle',"
              " 0, '[]', 1, 1, 0, 256, 256, 0, 0)", slots=json.dumps(_SLOTS))
    await run("INSERT INTO uploaded_files (id, original_filename, stored_path, plates, uploaded_at,"
              " relative_path, folder, size_bytes, content_hash, mtime, missing)"
              " VALUES (1, 'benchy.3mf', '', :plates, :t, 'benchy.3mf', '/', 0, '', 0, 0)", plates=json.dumps([{"plate_number": 1, "filament_g": 12.5}]), t=NOW)
    await run("INSERT INTO orders (id, order_type, customer, title, on_hold, parts, created_at, updated_at)"
              " VALUES (1, 'internal', 'Fixture shop', 'Fixture order', 0, :parts, :t, :t)",
              parts=json.dumps(FIXTURE_FACTS["order_parts"]), t=NOW)
    await run("INSERT INTO projects (id, name, customer, order_type, on_hold, created_at, updated_at)"
              " VALUES (1, 'Fixture project', '', 'internal', 0, :t, :t)", t=NOW)
    await run("INSERT INTO project_items (project_id, file_id, quantity, quantity_completed, quantity_failed, filament_type,"
              " filament_color, filament_id, color_hex, sort_order) VALUES (1, 1, 2, 0, 0, 'PLA', 'FFFFFF', :f, '#FFFFFF', 0)", f=FIXTURE_FACTS["filament_id_by_table"]["project_items"])
    await run("INSERT INTO jobs (id, uploaded_file_id, plate_number, order_id, project_id, status, queue_position, created_at,"
              " updated_at) VALUES (1, 1, 1, 1, 1, 'queued', 1.0, :t, :t)", t=NOW)
    await run("INSERT INTO job_printer_configs (job_id, printer_id, print_profile, filament_id, filament_type, filament_color,"
              " tool_index, slice_failed) VALUES (1, 1, '0.20mm Standard', :f, 'PLA', 'FFFFFF', 0, 0)",
              f=FIXTURE_FACTS["filament_id_by_table"]["job_printer_configs"])
    await run("INSERT INTO job_model_targets (job_id, machine_profile, print_profile, filament_id, filament_type, filament_color)"
              " VALUES (1, 'Bambu Lab X1C 0.4 nozzle', '0.20mm Standard', :f, 'PETG', '000000')",
              f=FIXTURE_FACTS["filament_id_by_table"]["job_model_targets"])
    for i, (name, scopes) in enumerate(FIXTURE_FACTS["api_keys"].items(), start=1):
        await run("INSERT INTO api_keys (name, key_prefix, key_hash, scopes, enabled, created_at, admin_session)"
                  " VALUES (:n, :p, :h, :s, 1, :t, :adm)", n=name, p=f"fix{i:05d}", h=f"{i:064x}",
                  s=json.dumps(scopes), t=NOW, adm=1 if name == "Admin session" else 0)


async def _build(path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.begin() as conn:
            await conn.execute(text(_CREATE_TABLE))
            for m in [m for m in _MIGRATIONS if m.version <= 33]:
                await m.up(conn)
                await conn.execute(text("INSERT INTO schema_migrations (version, name) VALUES (:v, :n)"),
                                   {"v": m.version, "n": m.name})
            # v001 builds the *current* models (tables added by later phases too): drop what post-v032 migrations own.
            await v033_slice_cache.down(conn)
            await conn.execute(text("DELETE FROM schema_migrations WHERE version = 33"))
            await v085_plate_closeout.down(conn)                       # the historical fixture must not carry v085 columns
            await v082_printer_topology.down(conn)
            await v071_slicer_sends.down(conn)
            await v070_target_intent.down(conn)
            await v069_job_bed_requirement.down(conn)
            await v067_printer_configured.down(conn)                   # the historical fixture must not carry v067 columns
            await v066_attempt_inventory.down(conn)                    # the historical fixture must not carry v066 columns
            await v065_unmatched_filaments.down(conn)                  # the historical fixture must not carry v065 columns
            await v064_part_sizes.down(conn)                           # the historical fixture must not carry v064 columns
            await v063_pools.down(conn)                                # the historical fixture must not carry v063 columns
            await v062_part_waivers.down(conn)                         # the historical fixture must not carry v062 tables/columns
            await v061_project_item_kinds.down(conn)                   # the historical fixture must not carry v061 columns
            await v060_print_results.down(conn)                        # the historical fixture must not carry v060 columns
            await v059_project_groups.down(conn)                       # the historical fixture must not carry v059 tables/columns
            await v057_printer_slicing_defaults.down(conn)             # the historical fixture must not carry v057 columns
            await v053_filament_tuple.down(conn)                       # drops the ask_* columns create_all added
            await v052_model_slicer_profiles.down(conn)                # back to printers.current_orca_printer_profile + machine_profile targets
            await v036_inventory_refs.down(conn)                       # drops the material_* columns create_all added
            await conn.execute(text("ALTER TABLE jobs DROP COLUMN deduction_note"))   # added by create_all (v037)
            for table in _POST_V032_TABLES:
                await conn.execute(text(f"DROP TABLE IF EXISTS {table}"))
            await _seed(conn)
    finally:
        await engine.dispose()


async def build_v032_fixture_db(path: Path) -> Path:
    """Create the fixture at `path` (must not exist) and return it. Use `tmp_path / "v032.db"`."""
    return await v032_db_at(path, max_version=32)


async def migrate_to(conn, max_version: int | None = None) -> None:
    """Apply every registered migration up to `max_version` (all of them when None) that `conn` has not applied yet: what
    `run_migrations` does, stopped at a version so a migration can be tested in the schema it first ran against."""
    await conn.execute(text(_CREATE_TABLE))
    applied = {r[0] for r in (await conn.execute(text("SELECT version FROM schema_migrations"))).fetchall()}
    for m in _MIGRATIONS:
        if (max_version is None or m.version <= max_version) and m.version not in applied:
            await m.up(conn)
            await conn.execute(text("INSERT INTO schema_migrations (version, name) VALUES (:v, :n)"), {"v": m.version, "n": m.name})


# Built databases, per schema version, in a per-process scratch dir: the fixture is deterministic and migrations are
# pure functions of it, so each version is built once and every caller gets its own copy of the file.
_BUILT: dict[int | None, Path] = {}


async def v032_db_at(path: Path, max_version: int | None = None) -> Path:
    """The v032 fixture migrated up to `max_version` (every migration when None), copied to `path` (must not exist)."""
    path = Path(path)
    assert not path.exists(), f"{path} already exists"
    if max_version not in _BUILT:
        built = _scratch_dir() / f"v{max_version or 'head'}.db"
        if max_version == 32:
            await _build(built)
        else:
            shutil.copyfile(await v032_db_at(built.with_suffix(".base"), 32), built)
            engine = create_async_engine(f"sqlite+aiosqlite:///{built}")
            try:
                async with engine.begin() as conn:
                    await migrate_to(conn, max_version)
            finally:
                await engine.dispose()
        _BUILT[max_version] = built
    shutil.copyfile(_BUILT[max_version], path)
    return path


async def dump_tables(conn) -> dict:
    """Every table's rows as JSON-able dicts (JSON columns left as stored text), ordered by rowid: the fixture's golden form."""
    names = [r[0] for r in (await conn.execute(text(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"))).fetchall()]
    out: dict[str, list] = {}
    for n in names:
        rows = (await conn.execute(text(f'SELECT * FROM "{n}" ORDER BY rowid'))).mappings().all()
        if n != "schema_migrations" and rows:
            out[n] = [dict(r) for r in rows]
    return out
