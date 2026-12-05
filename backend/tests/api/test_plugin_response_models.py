"""The plugin / capability / Laminus / print-conversion response models must pass through every state those routes can be in
(type-safety R8): an installed plugin that is not loaded, a plugin that omits optional keys, a sidecar that is unconfigured or offline,
a sync that commits at once versus one parked behind a remap, an install that is only validated versus committed.

Each model is round-tripped from the sparsest dict its route can return: a key the producer never sets must stay absent, and a key it
sets to `null` must stay `null`."""
import pytest
from pydantic import TypeAdapter

from app.api.schemas.laminus import (
    CatalogPendingOut, CatalogStatusOut, CatalogSyncedOut, RemapConfirmedOut,
)
from app.api.schemas.plugins import (
    CapabilitiesOut, InstallPreviewOut, InstallResultOut, PluginDetailOut, PluginsOut, PluginTabSchemaOut, PluginTestOut,
    ProviderChoiceOut,
    RestartingOut, RestartStatusOut, UpdateCheckOut,
)
from app.api.schemas.settings import ConversionChoiceOut, PrintConversionOut
from app.models import InstalledPlugin


def _round_trip(model, data):
    return TypeAdapter(model).validate_python(data).model_dump(mode="json", exclude_unset=True)


def _install_info(**over):
    return {"status": "pending_restart", "version": "1.0.0", "previous_version": None, "publisher": None, "source_url": None, "ref": None,
            "commit_sha": None, "archive_sha256": "a" * 64, "installed_at": "2026-01-01T00:00:00", "error": None, "can_rollback": False,
            "can_check_updates": False, **over}


# ---- plugins ----------------------------------------------------------------------------------------------------------------------

def test_an_installed_but_not_loaded_plugin_keeps_its_stripped_down_ui():
    """`GET /plugins` lists a staged / failed-to-load package with no `redirects` or `connection_status` in `ui`."""
    unloaded = {"id": "p", "name": "p", "version": "1", "can_test_connection": False, "description": "", "docs_url": None, "source": "upload",
                "loaded": False, "install": _install_info(), "provides": [], "requires": [], "optional": [], "defines": [], "diagnostics": [],
                "ui": {"mode": "section", "nav_label": "p", "nav_placement": "settings", "nav_icon": None, "tabs": []},
                "enabled": False, "active": False, "error": None}
    body = {"plugins": [unloaded], "selections": {}, "pending": []}
    assert _round_trip(PluginsOut, body) == body


def test_a_loaded_plugin_keeps_redirects_and_connection_status():
    ui = {"mode": "page", "nav_label": "n", "nav_placement": "main", "nav_icon": "i",
          "tabs": [{"id": "t", "label": "T", "renderer": "schema", "component": None, "requires": None}],
          "redirects": [{"from": "/old", "tab": "t"}], "connection_status": False}
    loaded = {"id": "p", "name": "p", "version": "1", "can_test_connection": True, "description": "d", "docs_url": None, "source": "bundled",
              "loaded": True, "install": None,
              "provides": [{"capability": "c", "version": 1, "features": ["f"], "selected": True, "mode": "exclusive", "status": "serving",
                            "waiting_on": []}],
              "requires": [{"capability": "c", "min_version": 1}], "optional": [], "defines": ["d"], "ui": ui,
              "diagnostics": [{"scope": "ui.tab.t", "message": "m"}], "enabled": True, "active": True, "error": "boom"}
    body = {"plugins": [loaded], "selections": {"c": "p"}, "pending": [{"plugin_id": "p", "name": "p", "version": "1", "change": "install"}]}
    assert _round_trip(PluginsOut, body) == body


def test_plugin_detail_carries_the_plugin_owned_parts_untouched():
    detail = {"id": "p", "name": "p", "version": "1", "can_test_connection": False, "description": "", "docs_url": None, "source": "bundled",
              "loaded": True, "install": None, "provides": [], "requires": [], "optional": [], "defines": [], "diagnostics": [],
              "ui": {"mode": "section", "nav_label": "p", "nav_placement": "settings", "nav_icon": None, "tabs": [], "redirects": [],
                     "connection_status": False},
              "enabled": True, "active": False, "error": None, "printer_discovery": False,
              "settings": {"url": "x", "n": 1, "f": 1.5, "nested": {"a": [1, None]}}, "secrets": {"token": False},
              "settings_schema": {"type": "object", "properties": {"url": {"type": "string"}}}, "settings_schema_version": 1,
              "secret_fields": ["token"], "state": {}, "data": {"host_api": 1, "supported_host_api": [1], "table_prefix": "p_", "tables": [],
                                                              "migrations": {"shipped": [1, 2], "applied": [1]}}}
    assert _round_trip(PluginDetailOut, detail) == detail


def test_connection_test_bodies_keep_only_the_keys_the_route_sets():
    assert _round_trip(PluginTestOut, {"ok": True}) == {"ok": True}                              # a plugin whose test returns no dict
    assert _round_trip(PluginTestOut, {"ok": True, "version": None}) == {"ok": True, "version": None}
    assert _round_trip(PluginTestOut, {"ok": True, "version": "1.2", "state": "healthy"}) == {"ok": True, "version": "1.2", "state": "healthy"}
    failed = {"ok": False, "message": "refused", "state": "unavailable"}
    assert _round_trip(PluginTestOut, failed) == failed
    assert _round_trip(PluginTestOut, {"ok": False, "message": "refused"}) == {"ok": False, "message": "refused"}


def test_a_tab_document_keeps_the_keys_the_plugin_wrote():
    bare = {"title": "T", "blocks": []}                                    # `schema_version` is optional in the document
    assert _round_trip(PluginTabSchemaOut, bare) == bare
    doc = {"schema_version": 1, "title": "T", "blocks": [{"type": "table", "data": "x", "columns": [{"key": "a", "label": "A"}]}]}
    assert _round_trip(PluginTabSchemaOut, doc) == doc


# ---- install ----------------------------------------------------------------------------------------------------------------------

_PREVIEW = {"token": "t" * 32, "id": "p", "name": "P", "version": "1.0.0", "provides": [{"capability": "c", "version": 1}],
            "requires": [{"capability": "d", "min_version": 2}], "optional": [], "defines": [], "publisher": None, "description": "",
            "source": "upload", "source_url": None, "ref": None, "commit_sha": None, "archive_sha256": "a" * 64, "min_themis": None}
_RESULT = {"id": "p", "name": "P", "version": "1.0.0", "status": "pending_restart", "install": _install_info(), "restart_required": True}


@pytest.mark.parametrize("body", [{"preview": _PREVIEW}, _RESULT], ids=["validated", "installed"])
def test_install_stages_answer_with_a_preview_or_a_result(body):
    """Install / upgrade answer a union: a staged package (`preview`) or a committed one. Neither may turn into the other."""
    assert _round_trip(InstallPreviewOut | InstallResultOut, body) == body


def test_an_uninstall_result_may_have_no_install_info():
    body = {**_RESULT, "install": None, "status": "pending_removal"}
    assert _round_trip(InstallResultOut, body) == body


def test_update_check_restart_and_provider_choice_shapes_round_trip():
    update = {"update_available": False, "ref": "main", "current_commit": None, "latest_commit": "b" * 40}
    assert _round_trip(UpdateCheckOut, update) == update
    status = {"pending": [{"plugin_id": "p", "version": "1", "status": "pending_restart"}], "printing": ["A"]}
    assert _round_trip(RestartStatusOut, status) == status
    assert _round_trip(RestartStatusOut, {"pending": [], "printing": []}) == {"pending": [], "printing": []}
    assert _round_trip(RestartingOut, {"restarting": True}) == {"restarting": True}
    choice = {"capability": "c", "plugin_id": None, "explicit": True}
    assert _round_trip(ProviderChoiceOut, choice) == choice


# ---- capabilities -----------------------------------------------------------------------------------------------------------------

def test_a_dormant_capability_with_no_definer_or_providers_round_trips():
    dormant = {"id": "gone.cap", "version": 0, "label": "gone.cap", "description": "", "definer": None, "features": [], "required_methods": [],
               "selected": "p", "explicit": True, "status": "dormant", "waiting_on": [], "error": None, "providers": [], "requires_by": [],
               "mode": "exclusive", "dormant_default": None}
    full = {**dormant, "id": "c", "version": 2, "definer": "d", "mode": "choose_one", "features": ["f"], "required_methods": ["m"],
            "status": "error", "waiting_on": ["x"], "error": "e",
            "dormant_default": {"plugin_id": "p", "reason": "plugin_removed"},
            "providers": [{"plugin_id": "p", "name": "P", "version": 1, "enabled": False, "status": "disabled", "waiting_on": ["x"]}],
            "requires_by": [{"plugin_id": "q", "min_version": 1}]}
    body = {"capabilities": [dormant, full]}
    assert _round_trip(CapabilitiesOut, body) == body


# ---- Laminus ----------------------------------------------------------------------------------------------------------------------

def test_status_of_an_unconfigured_sidecar_keeps_its_nulls():
    body = {"cached": False, "cached_bytes": 0, "fetched_at": None, "laminus_configured": False, "laminus": None, "catalog_counts": None,
            "status": "unconfigured"}
    assert _round_trip(CatalogStatusOut, body) == body


def test_status_of_a_reachable_sidecar_keeps_number_types():
    body = {"cached": True, "cached_bytes": 10, "fetched_at": 1700000000.0, "laminus_configured": True,
            "laminus": {"catalog_loaded": True, "catalog_building": False, "profile_count": None},
            "catalog_counts": {"machine": 1, "process": 2, "filament": 3}, "status": "online"}
    out = _round_trip(CatalogStatusOut, body)
    assert out == body and type(out["fetched_at"]) is float
    assert type(_round_trip(CatalogStatusOut, {**body, "fetched_at": 7})["fetched_at"]) is int


def test_status_passes_the_sidecar_profile_count_through_whatever_its_shape():
    """e2e regression: the sidecar reports `catalog_profile_count` per kind; declaring it `int` made the route a 500."""
    body = {"cached": True, "cached_bytes": 10, "fetched_at": 1700000000.0, "laminus_configured": True,
            "laminus": {"catalog_loaded": True, "catalog_building": False,
                        "profile_count": {"machine": 1, "process": 1, "filament": 1}},
            "catalog_counts": {"machine": 1, "process": 1, "filament": 1}, "status": "online"}
    assert _round_trip(CatalogStatusOut, body) == body
    assert _round_trip(CatalogStatusOut, {**body, "laminus": {**body["laminus"], "profile_count": 42}}) == \
        {**body, "laminus": {**body["laminus"], "profile_count": 42}}


def test_a_sync_that_commits_at_once_is_not_confused_with_one_parked_behind_a_remap():
    ok = {"status": "ok", "bytes": 12}
    pending = {"status": "pending_remaps", "sync_id": "s",
               "pending": {"printers": [{"field": "machine_profile_override", "stale_value": "m", "options_kind": "machine", "required": True,
                                         "affected_printer_ids": [1], "affected_printer_names": ["A"], "affected_slots": [None]},
                           {"field": "model_machine_profile", "stale_value": "m", "options_kind": "machine", "required": True,
                            "affected_printer_ids": [], "affected_printer_names": [], "affected_slots": [], "affected_model_names": ["M"]}],
                           "jobs": [{"field": "print_profile", "stale_value": "p", "options_kind": "process", "required": False,
                                     "affected_config_ids": [3], "affected_file_names": ["job#1"]}],
                           "inventory_filaments": [{"printer_preset": "pp", "stale_name": "f", "required": False,
                                                    "affected_filament_ids": [4, "abc"], "affected_filament_names": ["PLA", "abc"]}]},
               "options": {"machine": ["m2"], "process": [], "filament": ["f2"]}, "inventory_error": None}
    union = CatalogSyncedOut | CatalogPendingOut
    assert _round_trip(union, ok) == ok
    assert _round_trip(union, pending) == pending
    assert _round_trip(union, {**pending, "inventory_error": "down"})["inventory_error"] == "down"


def test_confirmed_remap_round_trips():
    body = {"status": "ok", "applied": {"printers": 1, "jobs": 0, "inventory_filaments": 2}, "inventory_failures": ["filament 1: boom"]}
    assert _round_trip(RemapConfirmedOut, body) == body


# ---- print conversion -------------------------------------------------------------------------------------------------------------

def test_print_conversion_shapes_round_trip():
    empty = {"providers": [], "routes": [], "brands": []}
    assert _round_trip(PrintConversionOut, empty) == empty
    full = {"providers": [{"id": "p", "name": "P", "inputs": ["model_3mf"], "outputs": ["gcode"]}],
            "routes": [{"input_kind": "model_3mf", "output_kind": "gcode", "provider_plugin_id": None}],
            "brands": [{"id": "b", "name": "B", "provider_plugin_id": "p"}]}
    assert _round_trip(PrintConversionOut, full) == full
    assert _round_trip(ConversionChoiceOut, {"provider_plugin_id": None}) == {"provider_plugin_id": None}


# ---- through the routes -----------------------------------------------------------------------------------------------------------

async def test_the_plugin_list_serves_a_staged_package_and_every_loaded_plugin_detail_validates(client, session_factory):
    async with session_factory() as s:
        s.add(InstalledPlugin(plugin_id="ghost_pkg", version="1.0.0", name="", source="upload", archive_sha256="a" * 64,
                              installed_at="2026-01-01T00:00:00", status="pending_restart"))
        await s.commit()
    listing = (await client.get("/api/v1/plugins")).json()
    ghost = next(p for p in listing["plugins"] if p["id"] == "ghost_pkg")
    assert ghost["loaded"] is False and ghost["name"] == "ghost_pkg"
    assert set(ghost["ui"]) == {"mode", "nav_label", "nav_placement", "nav_icon", "tabs"}        # no redirects / connection_status
    assert ghost["install"]["status"] == "pending_restart"
    assert listing["pending"] == [{"plugin_id": "ghost_pkg", "name": "ghost_pkg", "version": "1.0.0", "change": "install"}]
    loaded = [p["id"] for p in listing["plugins"] if p["loaded"]]
    assert loaded
    for plugin_id in loaded:                              # every shipped plugin's settings model serializes as JSON
        r = await client.get(f"/api/v1/plugins/{plugin_id}")
        assert r.status_code == 200, (plugin_id, r.text)
        body = r.json()
        assert all(isinstance(v, bool) for v in body["secrets"].values())
        assert not set(body["secrets"]) & set(body["settings"])         # a secret field never shows up among the settings


async def test_the_capability_list_serves_every_state(client):
    r = await client.get("/api/v1/capabilities")
    assert r.status_code == 200
    items = r.json()["capabilities"]
    assert items and all({"id", "providers", "requires_by", "dormant_default"} <= set(i) for i in items)


async def test_choosing_no_provider_answers_with_a_null_plugin(client):
    r = await client.put("/api/v1/capabilities/printer.client/provider", json={"plugin_id": None})
    assert r.status_code in (200, 422), r.text
    if r.status_code == 200:
        assert r.json() == {"capability": "printer.client", "plugin_id": None, "explicit": True}


async def test_laminus_status_with_an_unconfigured_sidecar_over_the_route(client):
    from unittest.mock import patch

    from app.services import catalog_service
    catalog_service._catalog = None
    catalog_service._catalog_bytes = None
    catalog_service._catalog_fetched_at = None
    catalog_service._health_memo = None
    with patch("app.services.catalog_service.get_slicing_provider", return_value=None):
        r = await client.get("/api/v1/laminus/catalog/status")
    assert r.status_code == 200
    assert r.json() == {"cached": False, "cached_bytes": 0, "fetched_at": None, "laminus_configured": False, "laminus": None,
                        "catalog_counts": None, "status": "unconfigured"}


async def test_refresh_with_an_unconfigured_sidecar_stays_an_error_not_a_body(client):
    r = await client.post("/api/v1/laminus/catalog/refresh")
    assert r.status_code in (502, 503)
    assert set(r.json()) == {"detail"}


async def test_print_conversion_default_can_be_cleared(client):
    r = await client.put("/api/v1/settings/print-conversion/routes/model_3mf/gcode", json={"provider_plugin_id": None})
    assert r.status_code == 200 and r.json() == {"provider_plugin_id": None}
    listing = (await client.get("/api/v1/settings/print-conversion")).json()
    assert set(listing) == {"providers", "routes", "brands"}
    assert all(set(x) == {"input_kind", "output_kind", "provider_plugin_id"} for x in listing["routes"])


async def test_a_parked_remap_keeps_an_entry_exactly_as_the_service_built_it(client):
    """`affected_model_names` is only set for a model-mapping entry: the route must not add it as `null` to the others."""
    import json
    from unittest.mock import AsyncMock, patch

    from tests.catalog_helpers import catalog_from_dict, prime_catalog

    from app.services import catalog_service
    old = {"machine": [{"name": "M", "uuid": "m1"}], "process": [], "filament": []}
    new = {"machine": [], "process": [], "filament": []}
    prime_catalog(old)
    catalog_service._catalog_bytes = json.dumps(old).encode()
    catalog_service._pending_sync = None
    entry = {"field": "machine_profile_override", "stale_value": "M", "options_kind": "machine", "required": True,
             "affected_printer_ids": [1], "affected_printer_names": ["X"], "affected_slots": [None]}
    drift = {"pending": {"printers": [entry], "jobs": [], "inventory_filaments": []},
             "options": {"machine": [], "process": [], "filament": []}, "inventory_error": None}
    with patch("app.services.catalog_service.fetch_catalog", new_callable=AsyncMock) as fetch, \
         patch("app.services.catalog_utils.compute_drift", new_callable=AsyncMock) as compute:
        fetch.return_value = (json.dumps(new).encode(), catalog_from_dict(new))
        compute.return_value = drift
        r = await client.post("/api/v1/laminus/catalog/refresh")
    catalog_service._pending_sync = None
    assert r.status_code == 200
    assert r.json()["pending"]["printers"] == [entry]
