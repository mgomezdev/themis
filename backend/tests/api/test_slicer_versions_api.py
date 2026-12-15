"""BIZ-416 over HTTP: a printer's slicer version pin round-trips, the versions report lists pins behind the default, and
a saved slice made on a pinned release is never marked stale by a default upgrade."""
from unittest.mock import patch

from sqlalchemy import update

from app.models import SlicedVersion
from app.services import slice_cache
from tests.api.test_slice_cache_api import _version_for, library  # noqa: F401 — `library` is a fixture


async def test_pin_round_trips_and_blank_clears_it(client, create_printer):
    pid = await create_printer()
    assert (await client.get(f"/api/v1/printers/{pid}")).json()["pinned_slicer_version"] is None
    r = await client.patch(f"/api/v1/printers/{pid}", json={"pinned_slicer_version": " 2.2.0 "})
    assert r.status_code == 200, r.text
    assert (await client.get(f"/api/v1/printers/{pid}")).json()["pinned_slicer_version"] == "2.2.0"
    await client.patch(f"/api/v1/printers/{pid}", json={"pinned_slicer_version": ""})
    assert (await client.get(f"/api/v1/printers/{pid}")).json()["pinned_slicer_version"] is None


class _Provider:
    ENGINE_VERSIONS = True

    def engine_versions(self, timeout=None):
        return {"default": "2.5.1", "versions": ["2.5.1", "2.2.0"]}


async def test_versions_report_flags_a_pin_behind_the_default(client, create_printer):
    pid = await create_printer()
    await client.patch(f"/api/v1/printers/{pid}", json={"pinned_slicer_version": "2.2.0"})
    with patch("app.services.slicer_versions.effective_provider_id", return_value="laminus"), \
         patch("app.services.slicer_versions.slicing_provider_for", return_value=_Provider()):
        r = await client.get("/api/v1/slicer/versions")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["providers"][0]["default"] == "2.5.1"
    assert [(p["printer_id"], p["pinned_version"], p["default_version"], p["behind"], p["installed"])
            for p in body["pinned"]] == [(pid, "2.2.0", "2.5.1", True, True)]


async def test_a_default_upgrade_leaves_a_pinned_saved_slice_fresh(client, library, upload_3mf, session_factory):  # noqa: F811
    model = await upload_3mf("benchy.3mf")
    pinned, _ = await _version_for(session_factory, library, model, name="pinned.gcode.3mf", version="2.2.0")
    await _version_for(session_factory, library, model, name="default.gcode.3mf", version="2.5.1")
    async with session_factory() as s:
        await s.execute(update(SlicedVersion).where(SlicedVersion.id == pinned).values(slicer_pinned=True))
        await s.commit()
    upgraded = slice_cache.SlicerFingerprint("ph", "2.6.0")       # the provider's default moved on to 2.6.0
    with patch("app.api.routes.files.slicing_provider_for", return_value=object()), \
         patch("app.api.routes.files.slice_cache.cached_fingerprint", return_value=upgraded):
        body = (await client.get(f"/api/v1/files/{model}/sliced-versions")).json()
    by = {v["name"]: v for v in body}
    assert (by["pinned.gcode.3mf"]["stale"], by["pinned.gcode.3mf"]["stale_reasons"]) == (False, [])
    assert by["default.gcode.3mf"]["stale_reasons"] == ["slicer_version_changed"]
