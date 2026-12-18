"""Tests for catalog_utils.py — catalog_name_sets and compute_drift."""
from __future__ import annotations

import pytest
import pytest_asyncio
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Job, JobPrinterConfig, Printer, UploadedFile
from tests.catalog_helpers import catalog_from_dict as C
from app.plugins.capabilities.filament_inventory import InvMaterial, InventoryProviderError
from tests.fake_providers import FakeInventoryProvider
from tests.inventory_helpers import use_provider
from app.services.catalog_utils import catalog_name_sets, compute_drift


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def drift_session(session_factory):
    """A session on the shared per-test DB (so the plugin host, which `use_provider` configures, is wired to it too)."""
    async with session_factory() as session:
        yield session


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _add_printer(session: AsyncSession, **kwargs) -> Printer:
    defaults = dict(
        name="Printer A",
        printer_type="elegoo_centauri",
        connection_config={},
        machine_profile_override=None,
        loaded_filaments=[],
    )
    defaults.update(kwargs)
    p = Printer(**defaults)
    session.add(p)
    await session.commit()      # not flush: a held write lock makes the plugin host's own state write wait out busy_timeout (5 s)
    return p


async def _add_queued_job(
    session: AsyncSession,
    print_profile: str = "Standard Quality",
    filament_profile: str | None = None,
    status: str = "queued",
) -> tuple[Job, JobPrinterConfig]:
    """Add an UploadedFile + Job + JobPrinterConfig in one shot."""
    f = UploadedFile(
        original_filename="test.3mf",
        stored_path="/data/uploads/test.3mf",
        plates=[],
        uploaded_at=_now(),
    )
    session.add(f)
    await session.flush()

    p = await _add_printer(session)

    j = Job(
        uploaded_file_id=f.id,
        plate_number=1,
        queue_position=1.0,
        status=status,
        created_at=_now(),
        updated_at=_now(),
    )
    session.add(j)
    await session.flush()

    cfg = JobPrinterConfig(
        job_id=j.id,
        printer_id=p.id,
        print_profile=print_profile,
        filament_profile=filament_profile,
    )
    session.add(cfg)
    await session.flush()
    return j, cfg


# ---------------------------------------------------------------------------
# catalog_name_sets — pure function tests (no async needed)
# ---------------------------------------------------------------------------

def test_catalog_name_sets_normal():
    catalog = {
        "machine": [{"name": "Bambu X1C"}, {"name": "Bambu P1S"}],
        "process": [{"name": "0.20mm Standard"}],
        "filament": [
            {"name": "Bambu PLA Basic", "uuid": "aaaa-1111"},
            {"name": "Bambu ABS", "uuid": "bbbb-2222"},
        ],
    }
    machines, processes, filaments, uuids = catalog_name_sets(C(catalog))
    assert machines == {"Bambu X1C", "Bambu P1S"}
    assert processes == {"0.20mm Standard"}
    assert filaments == {"Bambu PLA Basic", "Bambu ABS"}
    assert uuids == {"aaaa-1111", "bbbb-2222"}


def test_catalog_name_sets_empty():
    machines, processes, filaments, uuids = catalog_name_sets(C({}))
    assert machines == set()
    assert processes == set()
    assert filaments == set()
    assert uuids == set()


def test_catalog_name_sets_missing_name_skipped():
    catalog = {
        "machine": [{"name": "Good Machine"}, {"uuid": "no-name-only-uuid"}],
        "process": [{}],
        "filament": [
            {"name": "Good Filament", "uuid": "uuid-good"},
            {"name": ""},          # falsy name — skip
            {"uuid": "uuid-only"}, # missing name — skip name, capture uuid
        ],
    }
    machines, processes, filaments, uuids = catalog_name_sets(C(catalog))
    assert machines == {"Good Machine"}
    assert processes == set()
    assert filaments == {"Good Filament"}
    # uuid-only entry has no "name" but has "uuid" — uuid IS captured
    assert uuids == {"uuid-good", "uuid-only"}


# ---------------------------------------------------------------------------
# compute_drift — async tests
# ---------------------------------------------------------------------------

OLD_CAT = {
    "machine": [{"name": "Bambu X1C"}],
    "process": [{"name": "0.20mm Standard"}],
    "filament": [{"name": "Bambu PLA Basic", "uuid": "aaaa-1111"}],
}
NEW_CAT_SAME = OLD_CAT  # no removals
NEW_CAT_ALL_DIFFERENT = {
    "machine": [{"name": "Bambu X1C"}],
    "process": [{"name": "0.20mm Standard"}],
    "filament": [{"name": "Bambu PLA Basic", "uuid": "aaaa-1111"}],
}


@pytest.mark.asyncio
async def test_compute_drift_no_removals_returns_none(drift_session):
    result = await compute_drift(C(OLD_CAT), C(NEW_CAT_SAME), drift_session)
    assert result is None


@pytest.mark.asyncio
async def test_compute_drift_removals_unreferenced_returns_none(drift_session):
    """Removed profile exists in diff but no DB rows reference it → None."""
    new_cat = {
        "machine": [{"name": "Bambu X1C New"}],  # removed "Bambu X1C"
        "process": [{"name": "0.20mm Standard"}],
        "filament": [{"name": "Bambu PLA Basic", "uuid": "aaaa-1111"}],
    }
    # No printers in DB at all → nothing stale references the removed machine
    result = await compute_drift(C(OLD_CAT), C(new_cat), drift_session)
    assert result is None


@pytest.mark.asyncio
async def test_compute_drift_stale_printer_profile(drift_session):
    """Two printers with the same stale machine profile → one grouped entry with both IDs."""
    # Add two printers both using "Bambu X1C" which is removed in new_cat
    p1 = await _add_printer(
        drift_session,
        name="Printer One",
        machine_profile_override="Bambu X1C",
    )
    p2 = await _add_printer(
        drift_session,
        name="Printer Two",
        machine_profile_override="Bambu X1C",
    )

    new_cat = {
        "machine": [{"name": "Bambu X1C New"}],
        "process": [{"name": "0.20mm Standard"}],
        "filament": [{"name": "Bambu PLA Basic", "uuid": "aaaa-1111"}],
    }

    result = await compute_drift(C(OLD_CAT), C(new_cat), drift_session)
    assert result is not None

    printer_entries = result["pending"]["printers"]
    # Should be exactly one group for (machine_profile_override, "Bambu X1C")
    assert len(printer_entries) == 1
    entry = printer_entries[0]
    assert entry["stale_value"] == "Bambu X1C"
    assert entry["field"] == "machine_profile_override"
    assert set(entry["affected_printer_ids"]) == {p1.id, p2.id}
    assert set(entry["affected_printer_names"]) == {"Printer One", "Printer Two"}


async def _add_mapping(session, model="m-x1c", profile="Bambu X1C", default=True, diameter=0.4):
    from app.models import PrinterModelRecord, PrinterModelSlicerProfile
    if await session.get(PrinterModelRecord, model) is None:
        session.add(PrinterModelRecord(id=model, plugin_id="bambu", manufacturer_id="bambu", model_id=model, display_name="X1C"))
        await session.flush()
    session.add(PrinterModelSlicerProfile(model_uuid=model, provider_plugin_id="laminus", nozzle_diameter_mm=diameter, flow="standard",
                                          machine_profile=profile, is_default=default))
    await session.flush()


@pytest.mark.asyncio
async def test_compute_drift_reports_a_removed_machine_profile_a_model_mapping_uses(drift_session):
    """BIZ-294: profiles live on the model mapping now; a removed one is reported with the printers of that model (and once)."""
    await _add_mapping(drift_session)
    on_model = await _add_printer(drift_session, name="On the model", model_uuid="m-x1c")
    await _add_printer(drift_session, name="Other model", model_uuid="m-other")
    new_cat = {"machine": [{"name": "Bambu X1C New"}], "process": [], "filament": []}

    result = await compute_drift(C(OLD_CAT), C(new_cat), drift_session)

    (entry,) = result["pending"]["printers"]
    assert entry["field"] == "model_slicer_profile" and entry["stale_value"] == "Bambu X1C" and entry["required"] is True
    assert entry["affected_printer_ids"] == [on_model.id] and entry["affected_printer_names"] == ["On the model"]


@pytest.mark.asyncio
async def test_compute_drift_reports_a_mapping_even_when_no_printer_uses_the_model_yet(drift_session):
    await _add_mapping(drift_session)
    new_cat = {"machine": [{"name": "Bambu X1C New"}], "process": [], "filament": []}

    result = await compute_drift(C(OLD_CAT), C(new_cat), drift_session)

    (entry,) = result["pending"]["printers"]
    assert entry["field"] == "model_slicer_profile" and entry["affected_printer_ids"] == []
    assert entry["affected_model_names"] == ["X1C"]


@pytest.mark.asyncio
async def test_compute_drift_ignores_mappings_whose_profile_survives(drift_session):
    await _add_mapping(drift_session, profile="Bambu P1S")
    new_cat = {"machine": [{"name": "Bambu P1S"}], "process": [{"name": "0.20mm Standard"}], "filament": [{"name": "Bambu PLA Basic", "uuid": "aaaa-1111"}]}
    assert await compute_drift(C(OLD_CAT), C(new_cat), drift_session) is None


@pytest.mark.asyncio
async def test_compute_drift_two_queued_jobs_same_stale_profile(drift_session):
    """Two queued jobs sharing the same stale print_profile → single grouped entry, two config IDs."""
    new_cat = {
        "machine": [{"name": "Bambu X1C"}],
        "process": [{"name": "0.20mm Standard New"}],  # removed "0.20mm Standard"
        "filament": [{"name": "Bambu PLA Basic", "uuid": "aaaa-1111"}],
    }

    _, cfg1 = await _add_queued_job(drift_session, print_profile="0.20mm Standard")
    _, cfg2 = await _add_queued_job(drift_session, print_profile="0.20mm Standard")

    result = await compute_drift(C(OLD_CAT), C(new_cat), drift_session)
    assert result is not None

    job_entries = result["pending"]["jobs"]
    # One group for print_profile="0.20mm Standard"
    process_entries = [e for e in job_entries if e["field"] == "print_profile"]
    assert len(process_entries) == 1
    entry = process_entries[0]
    assert entry["stale_value"] == "0.20mm Standard"
    assert set(entry["affected_config_ids"]) == {cfg1.id, cfg2.id}


@pytest.mark.asyncio
async def test_compute_drift_spoolman_stale_name(drift_session):
    """Spoolman filaments referencing a removed profile name → one grouped entry per (preset, name)."""
    # "Bambu PLA Basic" exists in OLD_CAT but is removed in new_cat
    new_cat = {
        "machine": [{"name": "Bambu X1C"}],
        "process": [{"name": "0.20mm Standard"}],
        "filament": [{"name": "Bambu PLA New", "uuid": "bbbb-9999"}],
    }

    # Two inventory filaments both have "Bambu PLA Basic" bound for the same printer preset
    stale = {"Bambu X1C 0.4 nozzle": ["Bambu PLA Basic"]}
    inventory = FakeInventoryProvider(materials=[
        InvMaterial(ref="1", name="Spool A", profile_links=stale),
        InvMaterial(ref="2", name="Spool B", profile_links=stale),
        InvMaterial(ref="3", name="Spool C", profile_links={"Bambu X1C 0.4 nozzle": ["Bambu PLA New"]}),   # still valid
    ])

    await use_provider(inventory)
    result = await compute_drift(C(OLD_CAT), C(new_cat), drift_session)

    assert result is not None
    spool_entries = result["pending"]["inventory_filaments"]
    # One entry grouped by (printer_preset, stale_name)
    assert len(spool_entries) == 1
    entry = spool_entries[0]
    assert entry["printer_preset"] == "Bambu X1C 0.4 nozzle"
    assert entry["stale_name"] == "Bambu PLA Basic"
    assert set(entry["affected_filament_ids"]) == {1, 2}
    assert set(entry["affected_filament_names"]) == {"Spool A", "Spool B"}


@pytest.mark.asyncio
async def test_compute_drift_spoolman_fetch_failure_sets_error(drift_session):
    """Spoolman HTTP failure → inventory_error set; printer hits still captured."""
    new_cat = {
        "machine": [{"name": "Bambu X1C New"}],  # remove "Bambu X1C"
        "process": [{"name": "0.20mm Standard"}],
        "filament": [{"name": "Bambu PLA New", "uuid": "bbbb-9999"}],
    }

    inventory = FakeInventoryProvider()
    inventory.fail_with = InventoryProviderError("connection refused", code="ConnectError")
    await use_provider(inventory)

    # Add a printer that references the removed machine profile
    await _add_printer(
        drift_session,
        name="Printer One",
        machine_profile_override="Bambu X1C",
    )

    result = await compute_drift(C(OLD_CAT), C(new_cat), drift_session)

    assert result is not None
    assert result["inventory_error"] == "connection refused"
    # Printer hit should still appear
    assert len(result["pending"]["printers"]) == 1
    # ...and the plugin host recorded the failure (its state is written to the DB first, then memory: a write lock held by
    # this test's session used to make that write wait out busy_timeout and give up)
    from app.plugins.host import plugin_host
    assert "connection refused" in (plugin_host.state("spoolman").get("last_error") or "")


@pytest.mark.asyncio
async def test_compute_drift_spoolman_disabled_skips_section(drift_session):
    """No inventory provider (Spoolman disabled/unconfigured) → no filaments are looked at."""
    new_cat = {
        "machine": [{"name": "Bambu X1C"}],
        "process": [{"name": "0.20mm Standard"}],
        "filament": [{"name": "Bambu PLA New", "uuid": "bbbb-9999"}],  # aaaa-1111 removed
    }

    # Add a printer to ensure something is returned (otherwise result is None)
    await _add_printer(
        drift_session,
        name="Printer X",
        machine_profile_override=None,
        loaded_filaments=[{"filament_profile": "Bambu PLA Basic", "slot": 0}],
    )

    result = await compute_drift(C(OLD_CAT), C(new_cat), drift_session)

    # If filament was stale, it should show in printers section even though spoolman skipped
    assert result is not None
    assert result["pending"]["inventory_filaments"] == []


@pytest.mark.asyncio
async def test_compute_drift_skips_inventories_without_profile_bindings(drift_session):
    new_cat = {
        "machine": [{"name": "Bambu X1C"}],
        "process": [{"name": "0.20mm Standard"}],
        "filament": [{"name": "Bambu PLA New", "uuid": "bbbb-9999"}],
    }
    inventory = FakeInventoryProvider(materials=[
        InvMaterial(ref="1", name="A", profile_links={"P": ["Bambu PLA Basic"]})], capabilities=frozenset())
    await use_provider(inventory)
    await _add_printer(
        drift_session, name="Printer X", machine_profile_override=None,
        loaded_filaments=[{"filament_profile": "Bambu PLA Basic", "slot": 0}],
    )
    result = await compute_drift(C(OLD_CAT), C(new_cat), drift_session)

    assert inventory.calls == []
    assert result["pending"]["inventory_filaments"] == [] and result["inventory_error"] is None


@pytest.mark.asyncio
async def test_compute_drift_lists_every_model_of_a_stale_profile_that_has_no_printers(drift_session):
    """Two models share the stale profile; one has a printer, the other none: both must be reachable by the user."""
    await _add_mapping(drift_session, model="m-a", profile="Bambu X1C")
    await _add_mapping(drift_session, model="m-b", profile="Bambu X1C")
    await _add_printer(drift_session, name="On A", model_uuid="m-a")
    new_cat = {"machine": [{"name": "Bambu X1C New"}], "process": [], "filament": []}

    result = await compute_drift(C(OLD_CAT), C(new_cat), drift_session)

    (entry,) = result["pending"]["printers"]
    assert entry["affected_printer_names"] == ["On A"]
    assert entry["affected_model_names"] == ["X1C"]          # the printer-less model (named after its record)
