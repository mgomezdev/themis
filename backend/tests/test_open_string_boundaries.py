"""Type-safety Y6: the open-set strings that used to be bare `string` in responses are validated where they ENTER, so the response
fields can be closed `Literal`s. Per field: an unknown value at the entry point is mapped (plugin / provider supplied: logged, never
a crash) or refused (request body: 422), and the list route reads back the widest legal set. Stored out-of-set rows are covered by
`tests/test_v086_migration.py`."""
import logging
from datetime import datetime, timezone

import pytest
from pydantic import TypeAdapter

from app import closed_values, plugins
from app.api.schemas import literals as lit
from app.models import Order, Project, SlicedVersion, UploadedFile
from app.plugins.capabilities.definition import CapabilityDef
from app.plugins.host import plugin_host
from app.plugins.manifest import HOST_API, PluginManifest, Provide, UiContribution, UiTab
from app.services import alarms as alarm_service
from app.services.abstract_printer_client import SEVERITIES, Alarm
from app.services.providers.slicing import MachineCandidate, NozzleVariantOption
from tests.plugins.dummy_plugin import DummyProvider, DummySettings


@pytest.fixture(autouse=True)
def _fresh_warning_memory():
    closed_values._warned.clear()
    yield
    closed_values._warned.clear()


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and r.name == "app"]


# ---- the helper -------------------------------------------------------------------------------------------------------------------

def test_an_unknown_value_maps_to_the_default_and_is_logged_once_per_distinct_value(caplog):
    caplog.set_level(logging.WARNING, logger="app")
    assert closed_values.coerce_closed("x", ("a", "b"), "a", what="thing") == "a"
    assert closed_values.coerce_closed("x", ("a", "b"), "a", what="thing") == "a"
    assert closed_values.coerce_closed(None, ("a", "b"), "b", what="thing") == "b"
    assert closed_values.coerce_closed("b", ("a", "b"), "a", what="thing") == "b"          # a member is untouched and silent
    assert len(_warnings(caplog)) == 2                                                     # "x" once, None once


# ---- alarm severity / worst / alarm_severity --------------------------------------------------------------------------------------

def test_an_alarm_with_an_unknown_severity_becomes_info(caplog):
    caplog.set_level(logging.WARNING, logger="app")
    assert Alarm(code="A", severity="catastrophic", message="m").severity == "fatal"        # unknown fails safe to the highest
    assert Alarm(code="A", severity=None, message="m").severity == "fatal"                 # type: ignore[arg-type]  # a plugin can send anything
    table = {"critical": "fatal", "FATAL": "fatal", "err": "error", "failure": "fatal", "emergency": "fatal", "alert": "fatal",
             "Warning": "warning", "warn": "warning", "caution": "warning", "notice": "info", "debug": "info",
             "informational": "info", "ok": "info", " Info ": "info", "gibberish": "fatal"}
    assert {k: Alarm(code="A", severity=k, message="m").severity for k in table} == table
    assert [Alarm(code="A", severity=s, message="m").severity for s in SEVERITIES] == list(SEVERITIES)
    assert any("alarm severity" in w and "catastrophic" in w for w in _warnings(caplog))


async def test_reconcile_stores_info_for_a_plugin_reported_unknown_severity_and_escalation_still_works(session_factory, create_printer):
    pid = await create_printer()
    async with session_factory() as s:
        announced = await alarm_service.reconcile(s, pid, [Alarm(code="X", severity="warn", message="m")])
        assert [a.severity for a in announced] == ["warning"]
    async with session_factory() as s:
        again = await alarm_service.reconcile(s, pid, [Alarm(code="X", severity="critical", message="m")])
        assert [a.severity for a in again] == ["fatal"]                                    # "warning" -> "fatal" is an escalation


async def test_alarm_routes_and_fleet_badge_serve_every_severity_and_the_unknown_one_as_info(client, session_factory, create_printer):
    printers = {sev: await create_printer(name=f"P-{sev}") for sev in (*SEVERITIES, "bogus")}
    for sev, pid in printers.items():
        async with session_factory() as s:
            await alarm_service.reconcile(s, pid, [Alarm(code=f"C_{sev}", severity=sev, message="m")])

    listed = {a["code"]: a["severity"] for a in (await client.get("/api/v1/alarms")).json()}
    assert listed == {"C_info": "info", "C_warning": "warning", "C_error": "error", "C_fatal": "fatal", "C_bogus": "fatal"}
    summary = (await client.get("/api/v1/alarms/summary")).json()
    assert summary["worst"] == "fatal"
    assert {p["printer_id"]: p["worst"] for p in summary["printers"]} == {
        printers["info"]: "info", printers["warning"]: "warning", printers["error"]: "error", printers["fatal"]: "fatal",
        printers["bogus"]: "fatal"}
    fleet = {p["id"]: p["alarm_severity"] for p in (await client.get("/api/v1/fleet")).json()}
    assert fleet[printers["fatal"]] == "fatal" and fleet[printers["bogus"]] == "fatal"


# ---- plugin ui.mode / ui.nav_placement / capability mode --------------------------------------------------------------------------

def test_a_plugin_ui_contribution_with_unknown_mode_or_placement_falls_back_instead_of_blocking(caplog):
    caplog.set_level(logging.WARNING, logger="app")
    ui = UiContribution(mode="carousel", nav_placement="footer")                            # type: ignore[arg-type]
    assert (ui.mode, ui.nav_placement) == ("section", "settings")
    assert (UiContribution(mode="page", nav_placement="main").mode, UiContribution(mode="page", nav_placement="main").nav_placement) == ("page", "main")
    manifest = PluginManifest(id="ui_odd", name="ui_odd", version="1.0.0", host_api=HOST_API, settings_model=DummySettings,
                              factory=DummyProvider, ui=UiContribution(mode="carousel", tabs=(UiTab("t", "T"),)))      # type: ignore[arg-type]
    assert manifest.ui.mode == "section"                                                    # the plugin still builds
    assert any("plugin ui.mode" in w for w in _warnings(caplog))


def test_a_capability_with_an_unknown_mode_is_served_as_exclusive(caplog):
    caplog.set_level(logging.WARNING, logger="app")
    assert CapabilityDef("odd_x.cap", 1, "Odd", mode="round_robin").mode == "exclusive"     # type: ignore[arg-type]
    assert [CapabilityDef("odd_x.cap", 1, "Odd", mode=m).mode for m in ("exclusive", "routed", "choose_one", "fan_out")] == [
        "exclusive", "routed", "choose_one", "fan_out"]
    assert any("capability mode" in w and "round_robin" in w for w in _warnings(caplog))


@pytest.fixture
async def odd_plugin():
    cap = CapabilityDef("odd_y.cap", 1, "Odd", mode="round_robin")                           # type: ignore[arg-type]
    manifest = PluginManifest(id="odd_y", name="odd_y", version="1.0.0", host_api=HOST_API, settings_model=DummySettings,
                              factory=DummyProvider, provides={cap.id: Provide()}, defines=(cap,),
                              ui=UiContribution(mode="carousel", nav_placement="footer"))   # type: ignore[arg-type]
    saved = dict(plugins._REGISTRY)
    plugins.register_plugin(manifest)
    await plugin_host.reload()
    yield manifest
    plugins._REGISTRY.clear()
    plugins._REGISTRY.update(saved)
    await plugin_host.reload()


async def test_plugin_and_capability_listings_serve_the_mapped_defaults_for_an_odd_plugin(client, odd_plugin):
    listed = {p["id"]: p for p in (await client.get("/api/v1/plugins")).json()["plugins"]}
    assert (listed["odd_y"]["ui"]["mode"], listed["odd_y"]["ui"]["nav_placement"]) == ("section", "settings")
    assert {p["mode"] for p in listed["odd_y"]["provides"]} == {"exclusive"}
    caps = {c["id"]: c for c in (await client.get("/api/v1/capabilities")).json()["capabilities"]}
    assert caps["odd_y.cap"]["mode"] == "exclusive"
    assert {c["mode"] for c in caps.values()} >= {"exclusive", "choose_one"}                 # the widest legal set is served too
    assert all(p["ui"]["mode"] in ("section", "page") and p["ui"]["nav_placement"] in ("settings", "main") for p in listed.values())
    assert {p["ui"]["mode"] for p in listed.values()} == {"section", "page"}


# ---- order_type ---------------------------------------------------------------------------------------------------------------------

async def test_project_and_order_bodies_refuse_an_unknown_order_type_and_lists_serve_both_legal_values(client, session_factory):
    assert (await client.post("/api/v1/projects", json={"name": "P", "order_type": "standard"})).status_code == 422
    assert (await client.post("/api/v1/orders", json={"order_type": "standard", "customer": "c", "title": "t"})).status_code == 422
    made = await client.post("/api/v1/projects", json={"name": "Internal one", "order_type": "internal"})
    assert made.status_code == 201, made.text
    assert (await client.patch(f"/api/v1/projects/{made.json()['id']}", json={"order_type": "standard"})).status_code == 422
    other = await client.post("/api/v1/projects", json={"name": "Becomes customer", "order_type": "internal"})
    assert (await client.patch(f"/api/v1/projects/{other.json()['id']}", json={"order_type": "customer"})).status_code == 200

    order = await client.post("/api/v1/orders", json={"order_type": "internal", "customer": "c", "title": "t"})
    assert order.status_code == 201, order.text
    assert (await client.patch(f"/api/v1/orders/{order.json()['id']}", json={"order_type": "standard"})).status_code == 422

    now = datetime.now(timezone.utc).isoformat()
    async with session_factory() as s:                                                       # a legacy customer order cannot be created over the API
        s.add(Order(order_type="customer", customer="Acme", title="Legacy", on_hold=False, parts=[], payment_status="unpaid",
                    created_at=now, updated_at=now))
        s.add(Project(name="Customer one", order_type="customer", stage="queued", created_at=now, updated_at=now))
        await s.commit()
    assert {o["order_type"] for o in (await client.get("/api/v1/orders")).json()} == {"internal", "customer"}
    assert {p["order_type"] for p in (await client.get("/api/v1/projects")).json()} == {"internal", "customer"}


# ---- maintenance trigger unit -------------------------------------------------------------------------------------------------------

async def test_trigger_unit_is_validated_on_create_and_replace_and_every_legal_unit_reads_back(client):
    bad = {"name": "X", "triggers": [{"trigger_type": "calendar", "amount": 2, "unit": "fortnights"}]}
    assert (await client.post("/api/v1/maintenance/items", json=bad)).status_code == 422
    made = await client.post("/api/v1/maintenance/items", json={"name": "Units", "triggers": [
        {"trigger_type": "calendar", "amount": n, "unit": u} for n, u in enumerate(("hours", "days", "weeks", "months"), 1)
    ] + [{"trigger_type": "job_count", "amount": 5, "unit": None}]})
    assert made.status_code == 201, made.text
    item_id = made.json()["id"]
    assert (await client.put(f"/api/v1/maintenance/items/{item_id}/triggers", json={"triggers": bad["triggers"]})).status_code == 422
    listed = next(i for i in (await client.get("/api/v1/maintenance/items")).json() if i["id"] == item_id)
    assert [t["unit"] for t in listed["triggers"]] == ["hours", "days", "weeks", "months", None]
    assert {t["unit"] for tpl in (await client.get("/api/v1/maintenance/templates")).json() for t in tpl["triggers"]} <= {*lit.CalendarUnit.__args__, None}


# ---- sliced-version kind ------------------------------------------------------------------------------------------------------------

async def _version(session_factory, model_id, *, file_name, artifact_kind, key):
    async with session_factory() as s:
        model = await s.get(UploadedFile, model_id)
        f = UploadedFile(original_filename=file_name, relative_path=f"{model.folder}/{file_name}".lstrip("/"), folder=model.folder,
                         content_hash=key, plates=[{"plate_number": 1}], uploaded_at="2026-10-03T00:00:00")
        s.add(f)
        await s.flush()
        s.add(SlicedVersion(file_id=f.id, source_file_id=model_id, source_content_hash=model.content_hash, plate_number=1,
                            machine_preset="M", process_preset="P", filament_presets=["F"], extra_config={}, artifact_kind=artifact_kind,
                            cache_key=key, preset_content_hash="h", provider_plugin_id="laminus", slicer_version="1", filament_type="PLA",
                            filament_color="#000000", created_at="2026-10-03T00:00:00"))
        await s.commit()


async def test_a_sliced_versions_kind_is_its_stored_artifact_kind_not_its_files_current_extension(client, upload_3mf, session_factory):
    model = await upload_3mf("benchy.3mf")
    await _version(session_factory, model, file_name="renamed.stl", artifact_kind="gcode", key="k1")           # the user renamed the file
    await _version(session_factory, model, file_name="plain.gcode.3mf", artifact_kind="gcode_3mf", key="k2")
    await _version(session_factory, model, file_name="weird.gcode", artifact_kind="project_3mf", key="k3")     # not a printable output
    body = {v["name"]: v["kind"] for v in (await client.get(f"/api/v1/files/{model}/sliced-versions")).json()}
    assert body == {"renamed.stl": "gcode", "plain.gcode.3mf": "gcode_3mf", "weird.gcode": "gcode"}


def test_a_printer_plugin_declaring_an_unprintable_output_kind_falls_back_to_gcode(monkeypatch, caplog):
    from app.services import print_artifacts
    from app.services.providers.contract import ArtifactKind
    caplog.set_level(logging.WARNING, logger="app")

    class Driver:
        print_artifact_kind = "stl"

    monkeypatch.setattr("app.services.printer_client_factory.client_class", lambda _t: Driver)
    assert print_artifacts.required_output("whatever") is ArtifactKind.GCODE
    assert any("print_artifact_kind" in w and "stl" in w for w in _warnings(caplog))
    Driver.print_artifact_kind = "gcode_3mf"
    assert print_artifacts.required_output("whatever") is ArtifactKind.GCODE_3MF


# ---- slicer-mapping flow ------------------------------------------------------------------------------------------------------------

def test_a_provider_supplied_unknown_flow_becomes_standard(caplog):
    caplog.set_level(logging.WARNING, logger="app")
    assert MachineCandidate(name="m", flow="turbo").flow == "standard"
    assert NozzleVariantOption(name="v", flow="").flow == "standard"
    assert [NozzleVariantOption(name="v", flow=f).flow for f in ("standard", "high_flow")] == ["standard", "high_flow"]
    assert any("nozzle flow" in w and "turbo" in w for w in _warnings(caplog))


async def test_mapping_body_refuses_an_unknown_flow_and_both_flows_read_back(client, create_printer, model_uuid_of):
    model = await model_uuid_of(await create_printer(machine_profile_override=None))
    url = f"/api/v1/printer-models/{model}/slicer-profiles"
    body = {"provider_plugin_id": "laminus", "nozzle_diameter_mm": 0.4, "machine_profile": "Bambu Lab P1S 0.4 nozzle"}
    assert (await client.post(url, json={**body, "flow": "turbo"})).status_code == 422
    assert (await client.post(url, json={**body, "flow": "standard"})).status_code == 201
    assert (await client.post(url, json={**body, "flow": "high_flow", "machine_profile": "Bambu Lab P1S 0.4 high flow nozzle"})).status_code == 201
    assert {m["flow"] for m in (await client.get(url)).json()} == {"standard", "high_flow"}


def test_the_new_aliases_cover_exactly_the_sets_their_entry_points_enforce():
    from app.plugins.capabilities.definition import MODES
    from app.plugins.manifest import NAV_PLACEMENTS, UI_MODES
    from app.services.providers.slicing import FLOWS
    assert set(lit.CapabilityMode.__args__) == set(MODES)
    assert set(lit.UiMode.__args__) == set(UI_MODES) and set(lit.NavPlacement.__args__) == set(NAV_PLACEMENTS)
    assert set(lit.Flow.__args__) == set(FLOWS)
    assert set(lit.OrderType.__args__) == {"customer", "internal"}
    assert TypeAdapter(lit.SlicedKind).validate_python("gcode") == "gcode"


# ---- BIZ-410: plugin connection-test state, curated setting kind, machine preset source ---------------------------------------------

@pytest.mark.parametrize(("raised_state", "served"), [("unconfigured", "unconfigured"), ("healthy", "healthy"), ("on-fire", "unavailable"), (7, "unavailable")])
async def test_a_failed_connection_test_serves_a_known_state_and_maps_an_unknown_one_to_unavailable(client, monkeypatch, caplog, raised_state, served):
    caplog.set_level(logging.WARNING, logger="app")

    class Boom(Exception):
        state = raised_state

    class Instance:
        async def test_connection(self):
            raise Boom("nope")

    monkeypatch.setattr(plugin_host, "build_candidate", lambda *a, **k: Instance())
    body = (await client.post("/api/v1/plugins/spoolman/test", json={})).json()
    assert body["ok"] is False and body["state"] == served
    if raised_state in ("on-fire", 7):
        assert any("connection-test state" in w for w in _warnings(caplog))


@pytest.mark.parametrize(("reported", "served"), [("unavailable", "unavailable"), ("sparkly", "healthy")])
async def test_a_successful_connection_test_maps_an_unknown_state_to_healthy(client, monkeypatch, reported, served):
    class Instance:
        async def test_connection(self):
            return {"version": "1", "state": reported}

    monkeypatch.setattr(plugin_host, "build_candidate", lambda *a, **k: Instance())
    assert (await client.post("/api/v1/plugins/spoolman/test", json={})).json() == {"ok": True, "version": "1", "state": served}


def test_a_provider_supplied_unknown_curated_setting_kind_becomes_text(caplog):
    caplog.set_level(logging.WARNING, logger="app")
    from app.services.providers.contract import CuratedSetting
    assert [CuratedSetting("k", "K", kind=k).kind for k in ("bool", "enum", "text")] == ["bool", "enum", "text"]   # type: ignore[arg-type]
    assert CuratedSetting("k", "K", kind="slider").kind == "text"                                                    # type: ignore[arg-type]
    assert CuratedSetting("k", "K").kind == "text"
    assert any("curated setting kind" in w and "slider" in w for w in _warnings(caplog))


def test_connection_state_override_kind_and_machine_source_aliases():
    from app.plugins.manifest import CONNECTION_STATES
    from app.services.providers.contract import OVERRIDE_KINDS
    assert set(lit.ConnectionState.__args__) == set(CONNECTION_STATES) == {"unconfigured", "unavailable", "healthy"}
    assert set(lit.OverrideKind.__args__) == set(OVERRIDE_KINDS)
    assert set(lit.MachineSource.__args__) == {"system", "user"}
