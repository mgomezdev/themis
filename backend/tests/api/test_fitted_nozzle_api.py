"""BIZ-456: changing one printer's fitted nozzle changes what it is sliced with (profile AND nozzle size), only for that printer, and
an editor can ask for the process profiles of a nozzle that isn't saved yet."""
import asyncio

import pytest

from app.models import Printer
from app.plugins.printer_topology import PrinterTopology
from app.services import print_start, printer_topology
from app.services.printer_manager import printer_manager
from tests.catalog_helpers import catalog_from_dict
from tests.fake_providers import FakeSlicingProvider, make_catalog

pytestmark = pytest.mark.asyncio

P1S = "Bambu Lab P1S {} nozzle"
SMALL = {"diameter_mm": 0.2, "flow": "standard"}
STOCK = {"diameter_mm": 0.4, "flow": "standard"}


@pytest.fixture(autouse=True)
def laminus_is_the_default(monkeypatch):
    monkeypatch.setattr("app.services.slicer_profiles.effective_provider_id", lambda preferred: preferred or "laminus")


@pytest.fixture
async def fleet(client, create_printer, model_uuid_of):
    """Two P1S of one model, mapped for 0.4 (default) and 0.2, both on the model default with a 0.4 mm topology."""
    a = await create_printer(name="Ventus", machine_profile_override=None)
    b = await create_printer(name="Stock", machine_profile_override=None)
    model = await model_uuid_of(a)
    for size in (0.4, 0.2):
        r = await client.post(f"/api/v1/printer-models/{model}/slicer-profiles", json={
            "provider_plugin_id": "laminus", "nozzle_diameter_mm": size, "machine_profile": P1S.format(size)})
        assert r.status_code == 201, r.text
    return a, b


async def row(session_factory, pid) -> Printer:
    async with session_factory() as s:
        return await s.get(Printer, pid)


def sizes(printer: Printer) -> list[float]:
    return [t["nozzle_mm"] for t in printer.topology["tools"]]


async def fit(client, pid, nozzle):
    r = await client.patch(f"/api/v1/printers/{pid}", json={"nozzle_variant": nozzle})
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_swapped_nozzle_changes_the_profile_and_the_slicing_size_of_that_printer_only_and_back(client, fleet, session_factory):
    swapped, other = fleet
    before = (await row(session_factory, swapped)).topology_revision

    assert (await fit(client, swapped, SMALL))["machine_profile"] == P1S.format(0.2)

    now = await row(session_factory, swapped)
    assert sizes(now) == [0.2] and now.topology_config["nozzle_sizes_mm"] == [0.2]
    assert now.topology_revision == before + 1                  # a job sliced for the old nozzle can't start
    assert PrinterTopology.model_validate(now.topology).positions
    assert sizes(await row(session_factory, other)) == [0.4]
    assert (await client.get(f"/api/v1/printers/{other}")).json()["machine_profile"] == P1S.format(0.4)

    assert (await fit(client, swapped, None))["machine_profile"] == P1S.format(0.4)        # back to the model default
    now = await row(session_factory, swapped)
    assert sizes(now) == [0.4] and now.topology_config["nozzle_sizes_mm"] == [0.4]


async def test_saving_the_same_nozzle_again_leaves_the_sizes_the_printer_reported(client, fleet, session_factory):
    pid, _ = fleet
    async with session_factory() as s:
        printer = await s.get(Printer, pid)
        printer.topology = {**printer.topology, "tools": [{"id": "T0", "nozzle_mm": 0.6}]}
        await s.commit()
    before = await row(session_factory, pid)

    await fit(client, pid, None)                                # every save of the edit window sends the field

    after = await row(session_factory, pid)
    assert sizes(after) == [0.6]
    assert (after.topology_revision, after.topology_config) == (before.topology_revision, before.topology_config)


async def test_per_tool_sizes_survive_naming_the_same_size_and_follow_a_different_one(client, fleet, session_factory):
    pid, _ = fleet
    async with session_factory() as s:
        printer = await s.get(Printer, pid)
        printer.topology = {"tools": [{"id": "T0", "nozzle_mm": 0.4}, {"id": "T1", "nozzle_mm": 0.6}], "swapping": True,
                            "positions": [{"id": "0", "filament": None}, {"id": "1", "filament": None}]}
        await s.commit()

    await fit(client, pid, STOCK)                               # model default (0.4) -> 0.4 chosen explicitly
    assert sizes(await row(session_factory, pid)) == [0.4, 0.6]

    await fit(client, pid, SMALL)
    now = await row(session_factory, pid)
    assert sizes(now) == [0.2, 0.2] and now.topology_config["nozzle_sizes_mm"] == [0.2, 0.2]


class SilentNozzle:
    """A connected printer that does not report its nozzle, as the Centauri Carbon."""
    connected = True

    def refresh_topology(self, configuration):
        found = configuration.get("fitted_nozzle_mm")
        if not found:
            raise ValueError("Supply the installed nozzle size")
        return PrinterTopology.model_validate({"tools": [{"id": "T0", "nozzle_mm": found}],
                                               "positions": [{"id": "spool"}], "swapping": False})


async def test_choosing_the_nozzle_sets_up_a_connected_printer_that_cannot_report_it(client, fleet, session_factory, monkeypatch):
    pid, _ = fleet
    async with session_factory() as s:
        (await s.get(Printer, pid)).topology = None
        await s.commit()
    monkeypatch.setitem(printer_manager._clients, pid, SilentNozzle())
    monkeypatch.setattr(printer_manager, "_session_factory", session_factory)

    await fit(client, pid, STOCK)

    now = await row(session_factory, pid)
    assert sizes(now) == [0.4] and now.topology_error is None


async def test_choosing_the_nozzle_of_an_offline_printer_waits_for_its_first_read(client, fleet, session_factory, monkeypatch):
    pid, _ = fleet
    async with session_factory() as s:
        (await s.get(Printer, pid)).topology = None
        await s.commit()
    offline = SilentNozzle()
    offline.connected = False
    monkeypatch.setitem(printer_manager._clients, pid, offline)
    monkeypatch.setattr(printer_manager, "_session_factory", session_factory)

    await fit(client, pid, SMALL)

    now = await row(session_factory, pid)
    # the tool count is unknown, so no per-tool list is made up: a plugin refuses one of the wrong length
    assert now.topology is None and now.topology_error is None and now.topology_config == {"fitted_nozzle_mm": 0.2}


async def test_the_recorded_size_can_be_corrected_without_changing_the_nozzle(client, fleet, session_factory):
    """A printer set to 0.2 before the sizes were kept in step: its profile says 0.2, its recorded size 0.4."""
    pid, _ = fleet
    async with session_factory() as s:
        (await s.get(Printer, pid)).nozzle_variant = SMALL
        await s.commit()
    await fit(client, pid, SMALL)
    before = await row(session_factory, pid)
    assert sizes(before) == [0.4]

    r = await client.patch(f"/api/v1/printers/{pid}", json={"nozzle_variant": SMALL, "fit_nozzle": True})

    assert r.status_code == 200
    now = await row(session_factory, pid)
    assert sizes(now) == [0.2] and now.topology_revision == before.topology_revision + 1


async def test_a_new_flow_type_of_the_same_size_also_stops_jobs_sliced_before(client, fleet, session_factory, model_uuid_of):
    pid, _ = fleet
    r = await client.post(f"/api/v1/printer-models/{await model_uuid_of(pid)}/slicer-profiles", json={
        "provider_plugin_id": "laminus", "nozzle_diameter_mm": 0.4, "flow": "high_flow", "machine_profile": "P1S HF"})
    assert r.status_code == 201, r.text
    before = (await row(session_factory, pid)).topology_revision
    await fit(client, pid, {"diameter_mm": 0.4, "flow": "high_flow"})
    now = await row(session_factory, pid)
    assert sizes(now) == [0.4] and now.topology_revision == before + 1


@pytest.mark.parametrize("lock, body, lost", [
    (print_start.lock_for, {"queue_on": False}, {"queue_on": True}),
    (printer_topology.lock_for, {"nozzle_variant": SMALL, "enabled": False}, {"enabled": True}),
    (printer_topology.lock_for, {"fit_nozzle": True, "enabled": False}, {"enabled": True}),
])
async def test_a_save_that_waited_overrides_what_changed_meanwhile(client, fleet, session_factory, lock, body, lost):
    (pid, _), (field, meanwhile) = fleet, next(iter(lost.items()))
    async with session_factory() as s:
        setattr(await s.get(Printer, pid), field, not meanwhile)
        await s.commit()
    async with lock(pid):
        saving = asyncio.create_task(client.patch(f"/api/v1/printers/{pid}", json=body))
        done, _ = await asyncio.wait({saving}, timeout=0.3)
        assert not done
        async with session_factory() as s:
            setattr(await s.get(Printer, pid), field, meanwhile)
            await s.commit()
    assert (await saving).status_code == 200
    assert getattr(await row(session_factory, pid), field) is (not meanwhile)


async def test_a_printer_deleted_while_its_save_waits_is_a_404(client, fleet, session_factory):
    pid, _ = fleet
    async with printer_topology.lock_for(pid):
        saving = asyncio.create_task(client.patch(f"/api/v1/printers/{pid}", json={"nozzle_variant": SMALL}))
        done, _ = await asyncio.wait({saving}, timeout=0.3)
        assert not done
        async with session_factory() as s:
            await s.delete(await s.get(Printer, pid))
            await s.commit()
    assert (await saving).status_code == 404


async def test_a_refresh_in_flight_does_not_undo_the_new_size(client, fleet, session_factory):
    pid, _ = fleet
    async with printer_topology.lock_for(pid):                  # what a refresh holds while it talks to the printer
        saving = asyncio.create_task(fit(client, pid, SMALL))
        done, _ = await asyncio.wait({saving}, timeout=0.3)
        assert not done and sizes(await row(session_factory, pid)) == [0.4]
        renamed = await asyncio.wait_for(client.patch(f"/api/v1/printers/{pid}", json={"name": "V", "nozzle_variant": None}), 5)
        assert renamed.status_code == 200                       # a save that doesn't touch the nozzle never waits
    await saving
    assert sizes(await row(session_factory, pid)) == [0.2]


CATALOG = {"machine": [{"name": P1S.format(s), "uuid": f"m{s}"} for s in (0.2, 0.4)], "filament": [],
           "process": [{"name": f"Process {s}", "uuid": f"p{s}", "compatible_printers": [P1S.format(s)]} for s in (0.2, 0.4)]}


async def test_an_editor_can_list_and_save_the_process_of_a_nozzle_it_has_not_saved_yet(client, fleet, monkeypatch):
    pid, _ = fleet
    async def catalog():
        return catalog_from_dict(CATALOG)
    monkeypatch.setattr("app.api.routes.printers._fetch_sidecar_catalog", catalog)
    monkeypatch.setattr("app.api.routes.printers.get_slicing_provider", lambda: None)
    url = f"/api/v1/printers/{pid}"

    assert (await client.get(f"{url}/profiles")).json()["print_profiles"] == ["Process 0.4"]
    draft = await client.get(f"{url}/profiles", params={"machine_profile": P1S.format(0.2)})
    assert draft.json()["print_profiles"] == ["Process 0.2"]

    refused = await client.patch(url, json={"nozzle_variant": SMALL, "default_process_profile": "Process 0.4"})
    assert refused.status_code == 422 and (await client.get(url)).json()["nozzle_variant"] is None
    saved = await client.patch(url, json={"nozzle_variant": SMALL, "default_process_profile": "Process 0.2"})
    assert saved.status_code == 200 and saved.json()["default_process_profile"] == "Process 0.2"


async def test_draft_profiles_come_from_the_named_slicer_and_an_unknown_one_is_refused(client, fleet, monkeypatch):
    pid, _ = fleet
    own = FakeSlicingProvider(make_catalog(machines=(("Own", "m"),), processes=(("Own process", "p", ["Own"]),), filaments=()))
    monkeypatch.setattr("app.api.routes.printers.slicing_provider_for", lambda provider: own if provider == "laminus" else None)
    url = f"/api/v1/printers/{pid}/profiles"

    r = await client.get(url, params={"machine_profile": "Own", "provider_plugin_id": "laminus"})
    assert r.json()["print_profiles"] == ["Own process"]
    assert (await client.get(url, params={"machine_profile": "Own", "provider_plugin_id": "nope"})).status_code == 422
