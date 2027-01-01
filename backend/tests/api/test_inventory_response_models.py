"""The inventory response models must pass through every state a provider can leave a spool or material in (type-safety R7).

A Spoolman spool and a Local spool populate different optional fields, a cached row from an older build may lack keys, and a provider
may report numbers as `1000` or `1000.0`. Each model is round-tripped from the sparsest dict its route can return, and the routes are
driven with a provider that fills in nothing but `ref`."""
import pytest

from app.api.schemas.inventory import (
    FlushedOut, InvMaterialOut, InvSpoolListItemOut, InvSpoolOut, InventorySettingsOut, MaterialsOut, PendingWriteOut,
    PendingWritesOut, ResolvedLabelOut, ResumeTrackingOut, SpoolsOut, SyncNowOut, SyncStatusOut, TrackingOut,
)
from app.plugins.capabilities.filament_inventory import InvMaterial, InvSpool, TRACKS_WEIGHT
from tests.fake_providers import FakeInventoryProvider
from tests.inventory_helpers import use_provider


def _round_trip(model, data):
    return model.model_validate(data).model_dump(mode="json", exclude_unset=True)


def test_a_spool_with_only_its_required_field_stays_that_sparse():
    assert _round_trip(InvSpoolOut, {"ref": "1"}) == {"ref": "1"}          # no key becomes `null`: it was never reported
    assert _round_trip(InvMaterialOut, {"ref": "1"}) == {"ref": "1"}


def test_a_fully_populated_spool_keeps_every_key_and_null():
    full = {"ref": "1", "material_ref": "2", "material": {"ref": "2", "name": "n", "material": None, "subtype": None, "color_hex": "#FFFFFF",
                                                           "vendor": None, "density": 1.24, "diameter": 1, "nozzle_temp_c": 215, "profile_links": {"p": ["f"]},
                                                           "archived": True},
            "remaining_g": 0, "initial_g": 1000.0, "location": None, "label": "l", "archived": False, "url": None}
    assert _round_trip(InvSpoolOut, full) == full


def test_numbers_keep_their_python_type():
    out = _round_trip(InvSpoolOut, {"ref": "1", "remaining_g": 1000, "initial_g": 1000.0})
    assert (type(out["remaining_g"]), type(out["initial_g"])) == (int, float)


def test_an_extra_provider_key_passes_through_a_spool_and_a_material():
    spool = {"ref": "1", "material": {"ref": "2", "spoolman_extra": {"a": 1}}, "lot_nr": "X"}
    assert _round_trip(InvSpoolOut, spool) == spool
    assert _round_trip(InvSpoolListItemOut, {**spool, "unsynced": True}) == {**spool, "unsynced": True}


def test_the_lists_carry_a_bare_item_untouched():
    env = {"provider": "p", "stale": True, "as_of": "t"}
    assert _round_trip(MaterialsOut, {**env, "items": [{"ref": "1"}]}) == {**env, "items": [{"ref": "1"}]}
    assert _round_trip(SpoolsOut, {**env, "items": [{"ref": "1", "unsynced": False}]}) == {**env, "items": [{"ref": "1", "unsynced": False}]}


def test_sync_status_with_no_provider_round_trips():
    bare = {"provider": None, "capabilities": [], "enabled": False, "interval_minutes": 15, "last_sync_at": None, "last_attempt_at": None,
            "last_error": None, "last_error_code": None, "disconnected_since": None, "max_disconnect_minutes": None,
            "disconnect_alerted": False, "pending_count": 0, "cache_as_of": None}
    assert _round_trip(SyncStatusOut, bare) == bare
    assert _round_trip(SyncStatusOut, {**bare, "max_disconnect_minutes": "30"})["max_disconnect_minutes"] == "30"     # a free-form plugin setting


def test_no_provider_tracking_pending_and_settings_shapes_round_trip():
    assert _round_trip(TrackingOut, {"provider": None, "items": []}) == {"provider": None, "items": []}
    assert _round_trip(PendingWritesOut, {"provider": None, "items": []}) == {"provider": None, "items": []}
    settings = {"provider": None, "deduct_on_complete": True, "low_stock": {"default_g": None, "overrides": {}}}
    assert _round_trip(InventorySettingsOut, settings) == settings


def test_a_pending_write_keeps_its_nulls_and_number_types():
    row = {"id": 1, "provider": "p", "spool_ref": "7", "target_g": 100.0, "job_id": None, "printer_id": None, "source": "queue",
           "created_at": "t", "attempts": 0, "last_attempt_at": None, "last_error": None, "status": "conflict", "pre_weight_g": None,
           "conflict_current_g": 5.0}
    assert _round_trip(PendingWriteOut, row) == row


def test_the_small_acknowledgement_bodies_round_trip():
    for model, body in ((SyncNowOut, {"material_count": 0, "spool_count": 0}), (FlushedOut, {"applied": 0}),
                        (ResolvedLabelOut, {"spool_ref": None, "material_ref": "2"}),
                        (ResumeTrackingOut, {"provider": "p", "spool_ref": "7", "tracking": "ok"})):
        assert _round_trip(model, body) == body


async def test_the_routes_serve_a_provider_that_reports_nothing_but_a_ref(client):
    provider = FakeInventoryProvider(materials=[InvMaterial(ref="1")], spools=[InvSpool(ref="9", material_ref="1")],
                                     capabilities=frozenset({TRACKS_WEIGHT}))
    await use_provider(provider, plugin_id="fake_inventory")

    (m,) = (await client.get("/api/v1/inventory/materials")).json()["items"]
    (s,) = (await client.get("/api/v1/inventory/spools")).json()["items"]
    assert m == {"ref": "1", "name": "", "material": None, "subtype": None, "color_hex": None, "vendor": None, "density": None,
                 "diameter": None, "nozzle_temp_c": None, "profile_links": None, "archived": False}
    assert s == {"ref": "9", "material_ref": "1", "material": None, "remaining_g": None, "initial_g": None, "location": None, "label": "",
                 "archived": False, "lot": None, "url": None, "unsynced": False}


@pytest.mark.parametrize("path", ["/api/v1/inventory/sync-status", "/api/v1/inventory/tracking", "/api/v1/inventory/pending-writes",
                                  "/api/v1/inventory/settings"])
async def test_the_never_failing_reads_answer_200_with_no_provider(client, path):
    assert (await client.get(path)).status_code == 200
