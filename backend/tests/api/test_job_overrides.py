import tempfile
from tests.catalog_helpers import patch_cached_catalog, prime_catalog
from tests.fake_providers import FakeFormatProvider, FakeSlicingProvider
from app.services.providers.contract import OverrideInspection, SettingChange, SlotWarning
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock, patch

from httpx import AsyncClient

from app.services.slicer_service import SliceError, SliceRequest, SlicerService


async def test_create_job_stores_overrides(client: AsyncClient, upload_3mf, create_printer):
    file_id = await upload_3mf()
    printer_id = await create_printer()

    with patch("app.api.routes.jobs.queue_engine"):
        resp = await client.post("/api/v1/jobs", json={
            "uploaded_file_id": file_id,
            "plate_number": 1,
            "overrides": {"sparse_infill_pattern": "grid", "layer_height": "0.15"},
            "printer_configs": [{
                "printer_id": printer_id,
                "print_profile": "0.16mm Profile",
                "filament_type": "any",
                "filament_color": "any",
            }],
        })
    assert resp.status_code == 201
    job_id = resp.json()["id"]

    detail = await client.get(f"/api/v1/jobs/{job_id}/details")
    assert detail.status_code == 200
    assert detail.json()["overrides"] == {"sparse_infill_pattern": "grid", "layer_height": "0.15"}


async def test_create_job_strips_non_curated_override_keys(client: AsyncClient, upload_3mf, create_printer):
    """Non-curated keys (e.g. post_process) are silently dropped at the API boundary."""
    file_id = await upload_3mf()
    printer_id = await create_printer()

    with patch("app.api.routes.jobs.queue_engine"):
        resp = await client.post("/api/v1/jobs", json={
            "uploaded_file_id": file_id,
            "plate_number": 1,
            "overrides": {"layer_height": "0.15", "post_process": "rm -rf /", "unknown_key": "x"},
            "printer_configs": [{"printer_id": printer_id, "print_profile": "P", "filament_type": "any", "filament_color": "any"}],
        })
    assert resp.status_code == 201
    detail = await client.get(f"/api/v1/jobs/{resp.json()['id']}/details")
    assert detail.json()["overrides"] == {"layer_height": "0.15"}


async def test_create_job_without_overrides_is_null(client: AsyncClient, upload_3mf, create_printer):
    file_id = await upload_3mf()
    printer_id = await create_printer()

    with patch("app.api.routes.jobs.queue_engine"):
        resp = await client.post("/api/v1/jobs", json={
            "uploaded_file_id": file_id,
            "plate_number": 1,
            "printer_configs": [{"printer_id": printer_id, "print_profile": "Profile", "filament_type": "any", "filament_color": "any"}],
        })
    assert resp.status_code == 201
    job_id = resp.json()["id"]
    detail = await client.get(f"/api/v1/jobs/{job_id}/details")
    assert detail.json()["overrides"] is None


async def test_update_job_configs_clears_overrides_when_omitted(client: AsyncClient, upload_3mf, create_printer):
    """PATCH /configs without overrides field clears any previously-stored overrides."""
    file_id = await upload_3mf()
    printer_id = await create_printer()

    # Create job with overrides
    with patch("app.api.routes.jobs.queue_engine"):
        resp = await client.post("/api/v1/jobs", json={
            "uploaded_file_id": file_id,
            "plate_number": 1,
            "overrides": {"layer_height": "0.15"},
            "printer_configs": [{"printer_id": printer_id, "print_profile": "P", "filament_type": "any", "filament_color": "any"}],
        })
    job_id = resp.json()["id"]

    # PATCH without overrides field → overrides cleared
    with patch("app.api.routes.jobs.queue_engine"):
        await client.patch(f"/api/v1/jobs/{job_id}/configs", json={
            "printer_configs": [{"printer_id": printer_id, "print_profile": "P", "filament_type": "any", "filament_color": "any"}],
        })

    detail = await client.get(f"/api/v1/jobs/{job_id}/details")
    assert detail.json()["overrides"] is None


def test_slice_request_extra_config_defaults_empty():
    req = SliceRequest(
        job_id=1, source_3mf="/tmp/m.3mf", plate_number=1,
        machine_preset="machine", process_preset="process",
        filament_presets=["filament"],
    )
    assert req.extra_config == {}


def test_extra_config_forwarded_to_sidecar():
    """extra_config is passed through to slice_start so the sidecar merges it."""
    svc = SlicerService.__new__(SlicerService)
    svc._data_dir = Path(tempfile.mkdtemp())
    prime_catalog({
        "machine": [{"name": "MyPrinter", "uuid": "m1"}],
        "process": [{"name": "MyProcess", "uuid": "p1"}],
        "filament": [{"name": "MyFilament", "uuid": "f1"}],
    })

    req = SliceRequest(
        job_id=1, source_3mf="/tmp/m.stl", plate_number=1,
        machine_preset="MyPrinter", process_preset="MyProcess",
        filament_presets=["MyFilament"],
        extra_config={"sparse_infill_pattern": "grid", "layer_height": "0.15"},
    )
    from tests.slicing_env import slicing_provider
    fake = FakeSlicingProvider()
    with slicing_provider(fake):
        svc.slice(req)

    (spec,) = [c[1] for c in fake.calls if c[0] == "slice"]
    assert spec.extra_config == {"sparse_infill_pattern": "grid", "layer_height": "0.15"}   # curated overrides reach the slicer


def test_slice_raises_without_sidecar():
    """SlicerService.slice raises SliceError when no sidecar is configured."""
    svc = SlicerService.__new__(SlicerService)
    svc._data_dir = Path(tempfile.mkdtemp())
    req = SliceRequest(
        job_id=1, source_3mf="/tmp/m.stl", plate_number=1,
        machine_preset="m", process_preset="p", filament_presets=["f"],
    )
    with patch("app.services.providers.slicing.configured_server_url", return_value=None):
        with pytest.raises(SliceError, match="Settings -> Laminus"):
            svc.slice(req)


# ---------------------------------------------------------------------------
# POST /jobs/check-overrides — embedded 3MF settings vs the chosen presets
# ---------------------------------------------------------------------------

import io
import json
import zipfile

import pytest

from app.services.providers.slicing import SlicingProviderError
from tests.conftest import slice_info_xml

from tests.fake_providers import FakeSlicingProvider

_KEYS = {"has_embedded_settings", "has_findings", "setting_changes", "slot_warning"}  # what the frontend reads
_CATALOG = {
    "machine": [{"name": "Bambu Lab P1S 0.4", "uuid": "m-1"}],
    "process": [{"name": "0.20mm Standard", "uuid": "p-1"}],
    "filament": [
        {"name": "Generic PLA", "uuid": "f-generic", "compatible_printers": []},
        {"name": "Bambu PLA Basic", "uuid": "f-bambu", "compatible_printers": ["Bambu Lab P1S 0.4"]},
    ],
}


def _project_3mf(settings: dict, model_xml: str | None = None) -> bytes:
    """A 3MF that carries embedded slicer settings (what makes the override check run)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Metadata/slice_info.config", slice_info_xml([(1, 60, 5.0)]))
        zf.writestr("Metadata/plate_1.png", b"\x89PNG")
        zf.writestr("Metadata/project_settings.config", json.dumps(settings))
        if model_xml is not None:
            zf.writestr("Metadata/model_settings.config", model_xml)
    return buf.getvalue()


def _merge_calls(provider) -> list:
    return [c for c in provider.calls if c[0] == "merged_config"]


@pytest.fixture
def check(client: AsyncClient, tmp_path, upload_3mf, create_printer):
    """`await check(data=..., printer=..., sidecar=..., catalog=..., merged=..., **body)` -> (response, fake_provider).
    `sidecar=None` means no slicing provider is configured."""
    async def _check(*, data: bytes | None = None, sidecar: str | None = "http://laminus.test",
                     catalog=_CATALOG, merged: dict | Exception = None, printer: dict | None = None,
                     real_inspector: bool = True, inspection=None, **body):
        file_id = await upload_3mf(data=data)
        printer_id = await create_printer(**(printer or {}))
        payload = {"uploaded_file_id": file_id, "printer_id": printer_id, "print_profile": "0.20mm Standard",
                   "filament_profile": "Bambu PLA Basic", **body}
        provider = FakeSlicingProvider()
        fmt = FakeFormatProvider()
        if inspection is not None:
            fmt.inspection = inspection
        fmt_patch = patch("app.api.routes.jobs.get_format_provider", return_value=fmt) if not real_inspector \
            else nullcontext()    # real: exercise the Laminus (OrcaSlicer) inspection logic through the route
        if isinstance(merged, Exception):
            provider.fail_on["merged_config"] = merged
        else:
            provider.merged = merged if merged is not None else {}
        with patch("app.config.get_library_dir", return_value=tmp_path / "library"), \
             patch("app.services.providers.slicing.get_slicing_provider", return_value=provider if sidecar else None), \
             patch_cached_catalog(catalog), fmt_patch:
            resp = await client.post("/api/v1/jobs/check-overrides", json=payload)
        provider.fmt = fmt
        return resp, provider
    return _check


async def test_check_overrides_404_for_unknown_file_and_printer(client: AsyncClient, upload_3mf, create_printer):
    printer_id = await create_printer()
    resp = await client.post("/api/v1/jobs/check-overrides", json={
        "uploaded_file_id": 424242, "printer_id": printer_id, "print_profile": "0.20mm Standard"})
    assert (resp.status_code, resp.json()["detail"]) == (404, "File 424242 not found")

    file_id = await upload_3mf()
    resp = await client.post("/api/v1/jobs/check-overrides", json={
        "uploaded_file_id": file_id, "printer_id": 424243, "print_profile": "0.20mm Standard"})
    assert (resp.status_code, resp.json()["detail"]) == (404, "Printer 424243 not found")


async def test_check_overrides_bare_3mf_has_nothing_to_lose_and_never_calls_the_sidecar(check):
    resp, sidecar = await check()  # default fixture 3MF has no project_settings.config

    assert resp.status_code == 200
    assert resp.json() == {"has_findings": False, "setting_changes": [], "slot_warning": None,
                           "has_embedded_settings": False}
    assert _merge_calls(sidecar) == []


async def test_check_overrides_printer_without_active_preset_skips_the_diff(check):
    resp, sidecar = await check(data=_project_3mf({"layer_height": "0.2"}),
                                printer={"machine_profile_override": None})

    assert resp.json() == {"has_findings": False, "setting_changes": [], "slot_warning": None,
                           "has_embedded_settings": True}
    assert _merge_calls(sidecar) == []


@pytest.mark.parametrize("case, kwargs, error", [
    ("no sidecar configured", {"sidecar": None}, "Override check requires Laminus sidecar"),
    ("catalog unavailable", {"catalog": RuntimeError("boom")}, "Catalog unavailable: boom"),
    ("machine preset not in catalog", {"catalog": {**_CATALOG, "machine": []}},
     "Profile not found in sidecar: machine='Bambu Lab P1S 0.4' process='0.20mm Standard'"),
    ("process preset not in catalog", {"print_profile": "0.28mm Draft"},
     "Profile not found in sidecar: machine='Bambu Lab P1S 0.4' process='0.28mm Draft'"),
    ("catalog has no filaments", {"catalog": {**_CATALOG, "filament": []}},
     "No filament profiles found in sidecar catalog"),
    ("sidecar rejects the merge", {"merged": SlicingProviderError("merge failed")}, "merge failed"),
])
async def test_check_overrides_degrades_to_an_error_note_instead_of_blocking(check, case, kwargs, error):
    resp, _sidecar = await check(data=_project_3mf({"layer_height": "0.2"}), **kwargs)

    assert resp.status_code == 200, case
    assert resp.json() == {"has_findings": False, "setting_changes": [], "slot_warning": None,
                           "has_embedded_settings": True, "error": error}


async def test_check_overrides_reports_only_curated_settings_the_presets_would_change(check):
    embedded = {"layer_height": "0.2", "enable_support": "1", "wall_loops": ["3"], "fan_speed": "10"}
    merged = {"layer_height": "0.16", "enable_support": "1", "wall_loops": ["4"], "fan_speed": "99"}

    resp, sidecar = await check(data=_project_3mf(embedded), merged=merged)

    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == _KEYS
    assert body["has_embedded_settings"] is True and body["has_findings"] is True
    assert body["slot_warning"] is None
    # unchanged (enable_support) and non-curated (fan_speed) keys are not reported; list values are joined
    assert sorted(body["setting_changes"], key=lambda c: c["key"]) == [
        {"key": "layer_height", "from": "0.2", "to": "0.16"},
        {"key": "wall_loops", "from": "3", "to": "4"},
    ]
    assert _merge_calls(sidecar) == [("merged_config", "m-1", "p-1", ["f-bambu"])]


async def test_check_overrides_clean_when_presets_agree_with_the_file(check):
    resp, _ = await check(data=_project_3mf({"layer_height": "0.2"}), merged={"layer_height": "0.2"})

    assert resp.json() == {"has_embedded_settings": True, "setting_changes": [], "slot_warning": None,
                           "has_findings": False}


async def test_check_overrides_unknown_filament_falls_back_to_one_compatible_with_the_printer(check):
    _resp, sidecar = await check(data=_project_3mf({"layer_height": "0.2"}), filament_profile="Not A Filament")

    assert _merge_calls(sidecar) == [("merged_config", "m-1", "p-1", ["f-bambu"])]  # not the first-listed generic one


async def test_check_overrides_warns_when_the_file_uses_more_slots_than_the_printer_has(check):
    model_xml = '<config><metadata key="extruder" value="1"/><metadata key="extruder" value="3"/></config>'

    resp, _ = await check(data=_project_3mf({"layer_height": "0.2"}, model_xml=model_xml),
                          merged={"layer_height": "0.2"})

    body = resp.json()
    assert body["slot_warning"] == {"used_slots": 3, "printer_slots": 1}  # printer has no loaded slots -> 1
    assert (body["has_findings"], body["setting_changes"]) == (True, [])


async def test_check_overrides_serializes_the_providers_inspection_dto_to_the_unchanged_json(check):
    """The route delegates the file-format comparison to the offline FormatProvider and serializes its
    `OverrideInspection` DTO to the JSON the frontend reads (`from`/`to`, nested `slot_warning`), handing the provider
    the file, the merged config of the chosen presets and the printer's slot count."""
    inspection = OverrideInspection(
        has_embedded_settings=True,
        setting_changes=(SettingChange("layer_height", "0.2", "0.3"),),
        slot_warning=SlotWarning(used_slots=3, printer_slots=1),
    )
    resp, provider = await check(data=_project_3mf({"layer_height": "0.2"}), merged={"layer_height": "0.3"},
                                 real_inspector=False, inspection=inspection)
    assert resp.status_code == 200
    assert resp.json() == {
        "has_embedded_settings": True,
        "setting_changes": [{"key": "layer_height", "from": "0.2", "to": "0.3"}],
        "slot_warning": {"used_slots": 3, "printer_slots": 1},
        "has_findings": True,
    }
    (call,) = [c for c in provider.fmt.calls if c[0] == "inspect_overrides"]
    assert call[2] == 1   # slot count: a printer with no loaded filaments counts as one


async def test_check_overrides_diffs_against_the_printer_default_process_for_a_printer_default_config(check):
    """BIZ-358: print_profile "" means the printer's default process, so the diff resolves that preset, not ""."""
    from tests.catalog_helpers import catalog_from_dict
    compat = catalog_from_dict({"machine": _CATALOG["machine"], "filament": [],
                                "process": [{"name": "0.20mm Standard", "uuid": "p-1", "compatible_printers": ["Bambu Lab P1S 0.4"]}]})
    with patch("app.api.routes.printers._fetch_sidecar_catalog", return_value=compat):
        resp, sidecar = await check(data=_project_3mf({"layer_height": "0.2"}), print_profile="",
                                    printer={"default_process_profile": "0.20mm Standard"},
                                    merged={"layer_height": "0.28"})
    assert resp.status_code == 200, resp.text
    assert "error" not in resp.json()
    assert [c[2] for c in _merge_calls(sidecar)] == ["p-1"]


async def test_override_settings_lists_curated_keys_with_kinds_and_options(client: AsyncClient):
    resp = await client.get("/api/v1/jobs/override-settings")
    assert resp.status_code == 200
    by_key = {s["key"]: s for s in resp.json()}
    assert by_key["enable_support"] == {"key": "enable_support", "label": "Enable supports", "kind": "bool", "options": ["0", "1"]}
    assert by_key["brim_type"]["kind"] == "enum" and {"no_brim", "outer_only", "brim_ears"} <= set(by_key["brim_type"]["options"])
    assert by_key["layer_height"]["kind"] == "text" and by_key["layer_height"]["options"] == []


async def test_printer_slice_overrides_are_cleaned_stored_replaced_and_cleared(client: AsyncClient, create_printer):
    printer_id = await create_printer(slice_overrides={"brim_type": "outer_only", "post_process": "x"})
    assert (await client.get(f"/api/v1/printers/{printer_id}")).json()["slice_overrides"] == {"brim_type": "outer_only"}

    resp = await client.patch(f"/api/v1/printers/{printer_id}", json={"slice_overrides": {"enable_support": 1}})
    assert resp.json()["slice_overrides"] == {"enable_support": "1"}                # whole-dict replace, values as strings
    resp = await client.patch(f"/api/v1/printers/{printer_id}", json={"name": "renamed"})
    assert resp.json()["slice_overrides"] == {"enable_support": "1"}                # omitted: unchanged
    resp = await client.patch(f"/api/v1/printers/{printer_id}", json={"slice_overrides": None})
    assert resp.json()["slice_overrides"] == {}
    assert (await client.get(f"/api/v1/printers/{printer_id}")).json()["slice_overrides"] == {}


def _orca_3mf(settings: dict, process_diff: list[str]) -> bytes:
    return _project_3mf({**settings, "different_settings_to_system": [";".join(process_diff), "", ""]})


async def test_check_overrides_does_not_flag_3mf_changes_that_carry_over(check):
    """The file enabled supports; the chosen preset has them off. That change is re-applied when slicing, so nothing is
    lost. A curated value the author did NOT change (layer height, from the file's own preset) is still flagged."""
    data = _orca_3mf({"enable_support": "1", "layer_height": "0.2"}, ["enable_support"])
    resp, _ = await check(data=data, merged={"enable_support": "0", "layer_height": "0.16"})
    assert resp.json()["setting_changes"] == [{"key": "layer_height", "from": "0.2", "to": "0.16"}]


async def test_check_overrides_flags_what_the_job_and_printer_overrides_change(check):
    """job > 3MF > printer: the job's brim beats the file's; the printer's support type fills in under both."""
    data = _orca_3mf({"brim_type": "no_brim", "support_type": "normal(auto)"}, ["brim_type"])
    resp, _ = await check(data=data, merged={"brim_type": "auto_brim", "support_type": "normal(auto)"},
                          printer={"slice_overrides": {"brim_type": "outer_only", "support_type": "tree(auto)"}},
                          overrides={"brim_type": "brim_ears"})
    assert sorted(resp.json()["setting_changes"], key=lambda c: c["key"]) == [
        {"key": "brim_type", "from": "no_brim", "to": "brim_ears"},
        {"key": "support_type", "from": "normal(auto)", "to": "tree(auto)"},
    ]


@pytest.mark.parametrize("endpoint", ["verify-slice", "complete-manually"])
async def test_manual_slices_use_job_over_3mf_over_printer(client, tmp_path, upload_3mf, create_printer, endpoint):
    from tests.api.test_complete_manually import _fake_gcode_with_estimates
    with patch("app.config.get_library_dir", return_value=tmp_path / "library"):
        resp, seen = await _manual_slice_case(client, tmp_path, upload_3mf, create_printer, endpoint, _fake_gcode_with_estimates)
    assert resp.status_code == 200, resp.text
    # The job's input (+ bed type) and the printer's overrides travel separately; the provider puts the 3MF's own
    # changes between them (see tests/services/test_laminus_producer.py for that merge).
    assert seen == [({"curr_bed_type": "Textured PEI Plate", "enable_support": "1"},
                     {"brim_type": "outer_only", "support_type": "tree(auto)"})]


async def _manual_slice_case(client, tmp_path, upload_3mf, create_printer, endpoint, _fake_gcode_with_estimates):
    file_id = await upload_3mf(data=_orca_3mf({"brim_type": "no_brim", "wall_loops": "4"}, ["brim_type", "wall_loops"]))
    printer_id = await create_printer(slice_overrides={"brim_type": "outer_only", "support_type": "tree(auto)"},
                                      build_plate_type="Textured PEI Plate")
    with patch("app.api.routes.jobs.queue_engine"):
        job_id = (await client.post("/api/v1/jobs", json={
            "uploaded_file_id": file_id, "plate_number": 1, "overrides": {"enable_support": "1"},
            "printer_configs": [{"printer_id": printer_id, "print_profile": "0.20mm", "filament_type": "any", "filament_color": "any"}],
        })).json()["id"]
    seen = []

    async def fake_run_verify_slice(req, output_dir):
        seen.append((req.extra_config, req.printer_overrides))
        return _fake_gcode_with_estimates(output_dir)
    mock_qe = MagicMock()
    mock_qe._slicer._data_dir = tmp_path
    mock_qe.run_verify_slice = fake_run_verify_slice
    with patch("app.api.routes.jobs.queue_engine", mock_qe):
        resp = await client.post(f"/api/v1/jobs/{job_id}/{endpoint}", json={"printer_id": printer_id})

    return resp, seen


async def test_blank_job_and_target_override_values_are_dropped(client: AsyncClient, upload_3mf, create_printer):
    """An override added but left empty in the editor would reach the slicer as "" and fail the slice."""
    file_id = await upload_3mf()
    printer_id = await create_printer()
    with patch("app.api.routes.jobs.queue_engine"):
        resp = await client.post("/api/v1/jobs", json={
            "uploaded_file_id": file_id, "plate_number": 1,
            "overrides": {"layer_height": "", "brim_type": "outer_only"},
            "printer_configs": [{"printer_id": printer_id, "print_profile": "P", "filament_type": "any", "filament_color": "any",
                                 "overrides": {"wall_loops": " ", "enable_support": "1"}}],
        })
    assert resp.status_code == 201, resp.text
    detail = (await client.get(f"/api/v1/jobs/{resp.json()['id']}/details")).json()
    assert detail["overrides"] == {"brim_type": "outer_only"}
    assert detail["printer_configs"][0]["overrides"] == {"enable_support": "1"}


async def test_check_overrides_shows_the_providers_translations_of_the_files_settings(check):
    """BIZ-385: a Bambu "-1 = auto" the shipped Laminus rules clamp is reported, so nothing changes silently."""
    data = _orca_3mf({"raft_first_layer_expansion": "-1", "wall_loops": "3"}, ["raft_first_layer_expansion", "wall_loops"])
    resp, _ = await check(data=data, merged={"wall_loops": "3"})
    body = resp.json()
    assert body["translations"] == [{"key": "raft_first_layer_expansion", "action": "clamp", "from": "-1",
                                     "to_key": "raft_first_layer_expansion", "to": "0"}]
    assert body["has_findings"] is False and body["setting_changes"] == []     # informational: applied automatically
