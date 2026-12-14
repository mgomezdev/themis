"""Contract suite for SlicingProvider, run against the in-memory fake and the Laminus adapter
(backed by an in-process fake sidecar behind an httpx mock transport)."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from app.services.providers.contract import CuratedSetting, OverrideInspection, PlateEstimate, SettingChange
from app.services.providers.laminus import LaminusFormatProvider, LaminusSlicingProvider
from app.services.providers.slicing import SliceSpec, SlicingProviderError, configured_server_url, get_slicing_provider
from tests.fake_providers import FakeFormatProvider, FakeSlicingProvider, make_catalog

URL = "http://laminus.test"

_RAW_CATALOG = {
    "machine": [{"name": "Printer A", "uuid": "m-1"}],
    "process": [{"name": "0.20mm Standard", "uuid": "p-1", "compatible_printers": ["Printer A"]}],
    "filament": [{"name": "PLA @A", "uuid": "f-1", "compatible_printers": ["Printer A"]},
                 {"name": "PETG @A", "uuid": "f-2", "compatible_printers": ["Printer B"]}],
}


@pytest.fixture
def sidecar():
    """Patch every httpx.Client the adapter's sidecar client builds onto a fake Laminus.
    `sc.handler` overrides; `sc.requests` records; `sc.client_kwargs` records constructor kwargs."""
    sc = SimpleNamespace(handler=None, requests=[], client_kwargs=[], status="completed", gcode=b"G1 X0\n")
    real_client = httpx.Client

    def default(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/health":
            return httpx.Response(200, json={"status": "ok", "orcaslicer_version": "2.3.2"})
        if path == "/api/v1/profiles":
            data = [{**e, "type": kind} for kind, es in _RAW_CATALOG.items() for e in es]
            return httpx.Response(200, json={"data": data, "page": {"limit": 200, "next_cursor": None}})
        if path == "/api/v1/profiles/merged-config":
            body = json.loads(request.content)
            return httpx.Response(200, json={"machine_uuid": body["machine_uuid"], "layer_height": "0.2"})
        if path == "/api/v1/jobs":
            return httpx.Response(202, json={"id": "job-1", "status": "pending"})
        if path == "/api/v1/slice/prepared":
            return httpx.Response(200, json={"job_id": "job-1"})
        if path == "/api/v1/jobs/job-1":
            if sc.status == "failed":
                return httpx.Response(200, json={"status": "failed", "error": "bad geometry"})
            return httpx.Response(200, json={"status": "completed", "artifact": {"name": "out.gcode", "available": True}})
        if path == "/api/v1/jobs/job-1/artifact":
            return httpx.Response(200, content=sc.gcode)
        if path == "/api/v1/pack":
            return httpx.Response(200, content=b"PACKED")
        if path == "/api/v1/pack/mixed":
            return httpx.Response(200, content=b"MIXED")
        if path == "/api/v1/projects/inspect":
            return httpx.Response(200, json={"objects": [{"id": 3, "name": "Gear", "instances": 2}, {"id": 8, "name": "Axle"}]})
        return httpx.Response(404)

    def record(request):
        sc.requests.append(request)

    def factory(*args, **kwargs):
        sc.client_kwargs.append(dict(kwargs))
        kwargs.pop("transport", None)
        transport = httpx.MockTransport(sc.handler or default)
        hooks = {"request": [record]}
        return real_client(*args, transport=transport, event_hooks=hooks, **kwargs)

    with patch("app.services.providers.laminus.sidecar_client.httpx.Client", factory):
        yield sc


@pytest.fixture(params=["fake", "laminus"])
def provider(request, sidecar):
    if request.param == "fake":
        return FakeSlicingProvider(make_catalog(
            machines=(("Printer A", "m-1"),), processes=(("0.20mm Standard", "p-1"),),
            filaments=(("PLA @A", "f-1"), ("PETG @A", "f-2", ["Printer B"]))))
    return LaminusSlicingProvider(URL)


def _spec(tmp_path, **kw) -> SliceSpec:
    src = tmp_path / "model.3mf"
    src.write_bytes(b"PK")
    return SliceSpec(source_file=src, plate=1, machine_ref="m-1", process_ref="p-1", filament_refs=["f-1"], **kw)


def test_capabilities_declared(provider):
    assert provider.PREPARED_PROJECT
    assert not any(hasattr(provider, n) for n in ("ARRANGE", "PACK_MODELS", "arrange", "pack_models"))   # 3mf.construct now
    assert isinstance(provider.identity, str) and provider.identity


def test_health_returns_dict(provider):
    assert provider.health()["status"] == "ok"


def test_catalog_maps_presets_and_name_to_ref_lookup(provider):
    cat = provider.get_catalog()
    assert [(p.name, p.ref) for p in cat.machines] == [("Printer A", "m-1")]
    assert cat.ref_for("process", "0.20mm Standard") == "p-1"
    assert cat.ref_for("filament", "PETG @A") == "f-2"
    assert cat.ref_for("filament", "nope") is None
    assert cat.names("filament") == {"PLA @A", "PETG @A"}
    assert cat.refs("machine") == {"m-1"}
    pla = next(p for p in cat.filaments if p.ref == "f-1")
    assert pla.compatible_printers == ["Printer A"]
    assert next(p for p in cat.filaments if p.ref == "f-2").compatible_printers == ["Printer B"]


def test_catalog_raw_is_the_legacy_shape(provider):
    raw = provider.get_catalog().raw
    assert set(raw) >= {"machine", "process", "filament"}
    assert raw["machine"][0]["uuid"] == "m-1"


def test_merged_config_returns_dict(provider):
    assert provider.merged_config("m-1", "p-1", ["f-1"]) is not None


def test_slice_returns_artifact_path_with_bytes(provider, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    path = provider.slice(_spec(tmp_path), out)
    assert path.startswith(str(out))
    assert (out / path.rsplit("/", 1)[-1]).read_bytes()


# ---- Laminus-adapter specifics ----

def test_laminus_failed_poll_raises_neutral_error(sidecar, tmp_path):
    sidecar.status = "failed"
    with pytest.raises(SlicingProviderError, match="bad geometry"):
        LaminusSlicingProvider(URL).slice(_spec(tmp_path), tmp_path)


def test_laminus_slice_artifact_is_downloaded_to_the_status_filename(sidecar, tmp_path):
    sidecar.gcode = b"G28\nG1 X1\n"
    path = LaminusSlicingProvider(URL).slice(_spec(tmp_path), tmp_path)
    assert path == str(tmp_path / "out.gcode")
    assert (tmp_path / "out.gcode").read_bytes() == b"G28\nG1 X1\n"


def test_laminus_slice_sends_resolved_refs_plate_and_extra_config(sidecar, tmp_path):
    LaminusSlicingProvider(URL).slice(_spec(tmp_path, extra_config={"bed_type": "Textured PEI"}), tmp_path)
    start = next(r for r in sidecar.requests if r.url.path == "/api/v1/jobs")
    body = start.content.decode(errors="ignore")
    for needle in ('name="machine_uuid"', "m-1", "p-1", '["f-1"]', 'name="plate"', "Textured PEI", "geometry_only_retry"):
        assert needle in body


def test_laminus_omits_empty_extra_config_and_names_the_3mf_export(sidecar, tmp_path):
    LaminusSlicingProvider(URL).slice(_spec(tmp_path, export_3mf=True), tmp_path)
    body = next(r for r in sidecar.requests if r.url.path == "/api/v1/jobs").content.decode(errors="ignore")
    assert "extra_config" not in body
    assert "model.gcode.3mf" in body


def test_laminus_prepared_projects_use_the_prepared_endpoint(sidecar, tmp_path):
    LaminusSlicingProvider(URL).slice(_spec(tmp_path, prepared=True), tmp_path)
    paths = [r.url.path for r in sidecar.requests]
    assert "/api/v1/slice/prepared" in paths and "/api/v1/jobs" not in paths


def test_laminus_timeouts_unchanged(sidecar, tmp_path):
    p = LaminusSlicingProvider(URL)
    p.slice(_spec(tmp_path), tmp_path)
    assert sidecar.client_kwargs[-1]["timeout"] == 630           # slice client: just over sidecar's 600s
    p.health(timeout=2)
    assert sidecar.client_kwargs[-1]["timeout"] == 2             # explicit short health timeout honoured
    p.merged_config("m-1", "p-1", ["f-1"], timeout=10)
    assert sidecar.client_kwargs[-1]["timeout"] == 10
    import inspect
    from app.services.providers.laminus.sidecar_client import LaminusSidecarClient
    assert inspect.signature(LaminusSidecarClient.poll_status).parameters["timeout"].default == 620.0


def test_laminus_http_errors_map_to_neutral_error(sidecar):
    sidecar.handler = lambda request: httpx.Response(503, text="starting")
    with pytest.raises(SlicingProviderError, match="503"):
        LaminusSlicingProvider(URL).health()
    with pytest.raises(SlicingProviderError):
        LaminusSlicingProvider(URL).get_catalog()


# ---- accessor ----

def test_accessor_none_when_url_not_configured(monkeypatch):
    monkeypatch.delenv("LAMINUS_SIDECAR_URL", raising=False)
    assert get_slicing_provider() is None


def test_accessor_returns_laminus_adapter_when_configured(monkeypatch):
    monkeypatch.setenv("LAMINUS_SIDECAR_URL", URL)
    p = get_slicing_provider()
    assert isinstance(p, LaminusSlicingProvider) and p.identity == URL


# ---- Laminus catalog readiness / rebuild ----

def test_laminus_catalog_health_returns_body_on_200_and_building_marker_on_503(sidecar):
    p = LaminusSlicingProvider(URL)
    assert p.catalog_health()["status"] == "ok"
    sidecar.handler = lambda request: httpx.Response(503, text="building")
    assert p.catalog_health() == {"catalog_loaded": False, "catalog_building": True}
    sidecar.handler = lambda request: httpx.Response(500)
    with pytest.raises(SlicingProviderError, match="500"):
        p.catalog_health()


def test_laminus_catalog_health_uses_the_given_timeout_and_maps_transport_errors(sidecar):
    p = LaminusSlicingProvider(URL)
    p.catalog_health(timeout=5.0)
    assert sidecar.requests[-1].extensions["timeout"]["read"] == 5.0

    def boom(request):
        raise httpx.ConnectError("refused")
    sidecar.handler = boom
    with pytest.raises(SlicingProviderError, match="refused"):
        p.catalog_health()


@pytest.mark.parametrize("status, ok", [(200, True), (503, False), (500, False)])
def test_laminus_rebuild_request_accepts_200_only(sidecar, status, ok):
    sidecar.handler = lambda request: httpx.Response(status)
    p = LaminusSlicingProvider(URL)
    if ok:
        p.request_catalog_rebuild()
        req = sidecar.requests[-1]
        assert req.method == "POST" and req.url.path == "/api/v1/profiles/rescan"
        assert req.extensions["timeout"]["read"] == 10.0
    else:
        with pytest.raises(SlicingProviderError, match=f"Laminus rescan trigger returned {status}"):
            p.request_catalog_rebuild()


def test_laminus_rebuild_request_maps_transport_errors(sidecar):
    def boom(request):
        raise httpx.ConnectError("refused")
    sidecar.handler = boom
    with pytest.raises(SlicingProviderError, match="Could not reach Laminus sidecar: refused"):
        LaminusSlicingProvider(URL).request_catalog_rebuild()


# ---- slicer-specific file-format methods: the offline FormatProvider (BIZ-281) ----

@pytest.fixture(params=["fake", "laminus"])
def fmt(request):
    if request.param == "fake":
        return FakeFormatProvider()
    return LaminusFormatProvider()


def test_format_provider_is_a_separate_offline_object_and_never_none(sidecar, monkeypatch):
    """get_format_provider never returns None and does no I/O to a server; the slicing provider no longer carries the
    format methods."""
    from app.services.providers.format_provider import FormatProvider
    from app.services.providers.slicing import SlicingProvider, get_format_provider
    monkeypatch.delenv("LAMINUS_SIDECAR_URL", raising=False)
    f = get_format_provider()
    assert isinstance(f, FormatProvider) and not isinstance(f, SlicingProvider)
    assert get_slicing_provider() is None
    assert "enable_support" in f.curated_keys()
    assert not any(hasattr(SlicingProvider, n) for n in ("parse_estimates", "inspect_overrides", "curated_override_keys"))
    assert sidecar.requests == []


def test_curated_settings_are_key_label_pairs(fmt):
    settings = fmt.curated_settings()
    assert settings and all(isinstance(s, CuratedSetting) and s.key and s.label for s in settings)
    assert len({s.key for s in settings}) == len(settings)


def test_laminus_curated_settings_carry_their_display_labels():
    labels = {s.key: s.label for s in LaminusFormatProvider().curated_settings()}
    assert labels["sparse_infill_density"] == "Infill density"
    assert labels["layer_height"] == "Layer height"


def test_parse_estimates_returns_a_plate_estimate_dto(sidecar, tmp_path):
    gcode = tmp_path / "m.gcode"
    gcode.write_text("; filament used [g] = 1.25, 2.75\n; estimated printing time (normal mode) = 1h 2m 3s\n")
    assert LaminusFormatProvider().parse_estimates(str(gcode)) == PlateEstimate(4.0, 3723, (1.25, 2.75))
    assert sidecar.requests == []


def test_parse_estimates_of_unreadable_file_is_all_none(tmp_path):
    est = LaminusFormatProvider().parse_estimates(str(tmp_path / "nope.gcode"))
    assert est == PlateEstimate(None, None, None)


def test_inspect_overrides_returns_an_override_inspection_dto(sidecar, tmp_path):
    import zipfile
    proj = tmp_path / "p.3mf"
    with zipfile.ZipFile(proj, "w") as zf:
        zf.writestr("Metadata/project_settings.config", json.dumps({"enable_support": "1"}))
    result = LaminusFormatProvider().inspect_overrides(str(proj), {"enable_support": "0"}, 1)
    assert isinstance(result, OverrideInspection)
    assert result.has_findings is True
    assert result.setting_changes == (SettingChange("enable_support", "1", "0"),)
    assert sidecar.requests == []


def test_compatible_presets_filters_a_catalog_by_the_machines_compatible_printers_list(provider):
    cat = provider.get_catalog()
    assert [p.name for p in provider.compatible_presets(cat, "Printer A", "filament")] == ["PLA @A"]
    assert [p.name for p in provider.compatible_presets(cat, "Printer A", "process")] == ["0.20mm Standard"]
    assert provider.compatible_presets(cat, "Some Other Printer", "filament") == []


def _orca_catalog():
    """A catalog shaped like Laminus' over a real OrcaSlicer tree: vendor bundles under rel_path, universal presets with []."""
    from app.services.providers.laminus.adapter import catalog_from_legacy

    def f(name, rel, compat, source="system", **kw):
        return {"name": name, "uuid": rel, "rel_path": rel, "source": source, "compatible_printers": compat, **kw}
    return catalog_from_legacy({
        "machine": [f("Elegoo Centauri Carbon 0.4 nozzle", "Elegoo/machine/ECC/cc.json", [])],
        "process": [],
        "filament": [
            f("Elegoo PLA @ECC", "Elegoo/filament/ECC/pla.json", ["Elegoo Centauri Carbon 0.4 nozzle"]),
            f("Bambu PLA @X1C", "BBL/filament/pla.json", ["Bambu Lab X1 Carbon 0.4 nozzle"]),
            f("Generic PLA @System", "OrcaFilamentLibrary/filament/pla.json", []),          # Orca's universal library
            f("Elegoo Generic PETG", "Elegoo/filament/petg.json", []),                    # universal within its own bundle
            f("Creality Generic PLA", "Creality/filament/pla.json", []),                  # another vendor's universal
            f("My PLA", "default/filament/my.json", [], source="user"),                   # a user preset
            f("My PLA", "other/filament/my.json", [], source="user"),                     # same name twice: offered once
            f("fdm_filament_pla", "OrcaFilamentLibrary/filament/base.json", [], instantiation="false"),   # abstract base
        ]})


def test_laminus_compatible_presets_follow_orcas_universal_rule():
    """An empty compatible_printers means every printer (OrcaSlicer's rule): the shared library, the machine's own vendor bundle
    and user presets are offered; another vendor's universals and abstract bases are not."""
    names = sorted(p.name for p in LaminusSlicingProvider(URL).compatible_presets(
        _orca_catalog(), "Elegoo Centauri Carbon 0.4 nozzle", "filament"))
    assert names == ["Elegoo Generic PETG", "Elegoo PLA @ECC", "Generic PLA @System", "My PLA"]


def _with_user_machines():
    from app.services.providers.laminus.adapter import catalog_from_legacy
    cat = _orca_catalog()
    raw = dict(cat.raw)
    raw["machine"] = raw["machine"] + [
        {"name": "My Centauri", "uuid": "u-1", "rel_path": "default/machine/my.json", "source": "user",
         "inherits": "Elegoo Centauri Carbon 0.4 nozzle"},
        {"name": "My Centauri Fork", "uuid": "u-2", "rel_path": "default/machine/fork.json", "source": "user",
         "inherits": "My Centauri"},
        {"name": "Elegoo Centauri Clone 0.4 nozzle", "uuid": "s-2", "rel_path": "Elegoo/machine/clone.json",
         "source": "system", "inherits": "Elegoo Centauri Carbon 0.4 nozzle"},
    ]
    return catalog_from_legacy(raw)


def test_laminus_compatible_presets_follow_a_user_machines_direct_parent():
    """Orca offers a user printer the presets naming its direct parent, and its parent's vendor universals."""
    names = sorted(p.name for p in LaminusSlicingProvider(URL).compatible_presets(_with_user_machines(), "My Centauri", "filament"))
    assert names == ["Elegoo Generic PETG", "Elegoo PLA @ECC", "Generic PLA @System", "My PLA"]


def test_laminus_parent_rule_is_one_level_and_user_machines_only():
    cat = _with_user_machines()
    fork = {p.name for p in LaminusSlicingProvider(URL).compatible_presets(cat, "My Centauri Fork", "filament")}
    assert fork == {"Generic PLA @System", "My PLA"}                   # built on a user machine: no grandparent matching
    clone = {p.name for p in LaminusSlicingProvider(URL).compatible_presets(cat, "Elegoo Centauri Clone 0.4 nozzle", "filament")}
    assert "Elegoo PLA @ECC" not in clone and "Elegoo Generic PETG" in clone   # a system machine: own name + own bundle only


def test_laminus_compatible_presets_use_the_last_same_named_machine():
    """A user machine shadowing a system one of the same name is the one compatibility is judged for (the sidecar's lookup)."""
    from app.services.providers.laminus.adapter import catalog_from_legacy
    cat = _orca_catalog()
    raw = dict(cat.raw)
    raw["machine"] = raw["machine"] + [{"name": "Elegoo Centauri Carbon 0.4 nozzle", "uuid": "u-9",
                                        "rel_path": "default/machine/cc.json", "source": "user"}]
    names = {p.name for p in LaminusSlicingProvider(URL).compatible_presets(catalog_from_legacy(raw),
                                                                           "Elegoo Centauri Carbon 0.4 nozzle", "filament")}
    assert "Elegoo Generic PETG" not in names and "Elegoo PLA @ECC" in names


def test_resolved_compatible_presets_take_laminus_answer_mapped_to_the_catalog(sidecar):
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        return httpx.Response(200, json={"catalog_version": "v", "machine_ref": "machine:my-centauri", "presets": [
            {"ref": "filament:elegoo-pla-ecc", "uuid": "Elegoo/filament/ECC/pla.json", "name": "Elegoo PLA @ECC", "kind": "filament"},
            {"ref": "filament:my-pla", "uuid": "default/filament/my.json", "name": "My PLA", "kind": "filament"},  # by ref: the 1st of two
            {"ref": "filament:new", "uuid": "n-1", "name": "Not In Cache Yet", "kind": "filament"}]})
    sidecar.handler = handler
    got = LaminusSlicingProvider(URL).resolved_compatible_presets(_with_user_machines(), "My Centauri", "filament")
    assert seen["path"] == "/api/v1/profiles/machines/machine:my-centauri/presets"
    assert [p.name for p in got] == ["Elegoo PLA @ECC", "My PLA", "Not In Cache Yet"]
    assert got[0].raw.get("rel_path") == "Elegoo/filament/ECC/pla.json"     # the catalog's own preset, not a stub
    assert got[1].raw.get("rel_path") == "default/filament/my.json"          # matched by uuid, not the last same-named one


def test_resolved_compatible_presets_fall_back_when_laminus_is_unreachable_and_use_a_short_timeout(sidecar):
    timeouts = []

    def handler(request):
        timeouts.append(request.extensions.get("timeout", {}).get("read"))
        raise httpx.ConnectError("refused", request=request)
    sidecar.handler = handler
    got = {p.name for p in LaminusSlicingProvider(URL).resolved_compatible_presets(_with_user_machines(), "My Centauri", "filament")}
    assert got == {"Elegoo Generic PETG", "Elegoo PLA @ECC", "Generic PLA @System", "My PLA"}
    assert timeouts and all(t is not None and t <= 3.0 for t in timeouts)


def test_resolved_compatible_presets_fall_back_to_the_local_rule(sidecar):
    sidecar.handler = lambda request: httpx.Response(404, json={"catalog_version": "v", "error": "unknown_machine_ref"})
    got = {p.name for p in LaminusSlicingProvider(URL).resolved_compatible_presets(_with_user_machines(), "My Centauri", "filament")}
    assert got == {"Elegoo Generic PETG", "Elegoo PLA @ECC", "Generic PLA @System", "My PLA"}


def test_laminus_compatible_presets_without_a_machine_is_empty():
    assert LaminusSlicingProvider(URL).compatible_presets(_orca_catalog(), None, "filament") == []


def test_laminus_compatible_presets_for_a_machine_missing_from_the_catalog_skip_vendor_universals():
    """A renamed/removed machine profile must not leak every vendor's generics: only shared-library and user presets."""
    names = sorted(p.name for p in LaminusSlicingProvider(URL).compatible_presets(_orca_catalog(), "Gone Printer", "filament"))
    assert names == ["Generic PLA @System", "My PLA"]


def test_laminus_compatible_presets_scope_vendor_universals_by_exact_vendor_dir():
    """A machine with no rel_path matches no vendor bundle's universals."""
    cat = _orca_catalog()
    cat.machines[0].raw.pop("rel_path")
    names = {p.name for p in LaminusSlicingProvider(URL).compatible_presets(cat, "Elegoo Centauri Carbon 0.4 nozzle", "filament")}
    assert "Elegoo Generic PETG" not in names and "Generic PLA @System" in names


def test_default_compatible_presets_treats_an_empty_list_as_no_match():
    from app.services.providers.slicing import default_compatible_presets
    names = {p.name for p in default_compatible_presets(_orca_catalog(), "Elegoo Centauri Carbon 0.4 nozzle", "filament")}
    assert names == {"Elegoo PLA @ECC"}


def test_slicing_provider_resolves_through_the_gcode_produce_capability(monkeypatch):
    """Core names no slicer: the provider is whichever enabled plugin serves `gcode.produce`, and its id is the cache identity."""
    from app.plugins.host import plugin_host
    from app.services.providers.slicing import default_provider_id

    monkeypatch.setenv("LAMINUS_SIDECAR_URL", URL)
    assert default_provider_id() == "laminus"
    assert isinstance(get_slicing_provider(), LaminusSlicingProvider)
    monkeypatch.setattr(plugin_host, "is_enabled", lambda pid: False)       # the only provider is disabled
    assert get_slicing_provider() is None
    assert configured_server_url() is None


def test_resolver_prefers_an_enabled_selection_and_refuses_ambiguity(monkeypatch):
    from types import SimpleNamespace
    from app.plugins.host import plugin_host
    from app.services.providers import slicing

    two = lambda cap: [SimpleNamespace(id="a"), SimpleNamespace(id="b")]  # noqa: E731
    monkeypatch.setattr("app.plugins.providers_of", two)
    monkeypatch.setattr(plugin_host, "is_enabled", lambda pid: True)
    monkeypatch.setattr(plugin_host, "selected", lambda cap: None)
    assert slicing.default_provider_id() is None                      # two enabled, no selection: ambiguous
    monkeypatch.setattr(plugin_host, "selected", lambda cap: "b")
    assert slicing.default_provider_id() == "b"                       # the selection wins
    monkeypatch.setattr(plugin_host, "is_enabled", lambda pid: pid == "a")
    assert slicing.default_provider_id() is None                       # a disabled selection blocks instead of using the other provider
    monkeypatch.setattr(plugin_host, "is_enabled", lambda pid: False)
    assert slicing.default_provider_id() is None


def test_provider_without_an_adapter_is_unavailable_not_a_crash(monkeypatch, caplog):
    from app.plugins.host import plugin_host

    monkeypatch.setenv("LAMINUS_SIDECAR_URL", URL)
    monkeypatch.setattr(plugin_host, "build_candidate", lambda pid: object())
    with caplog.at_level("WARNING"):
        assert get_slicing_provider() is None
    assert "exposes no slicing_provider" in caplog.text


def test_format_provider_follows_the_default_plugin_and_falls_back_to_the_bundled_reader(monkeypatch):
    from app.services.providers import slicing
    from tests.fake_providers import FakeFormatProvider

    monkeypatch.setitem(slicing._FORMAT_REGISTRY, "other", FakeFormatProvider)
    monkeypatch.setattr(slicing, "default_provider_id", lambda: "other")
    assert isinstance(slicing.get_format_provider(), FakeFormatProvider)
    monkeypatch.setattr(slicing, "default_provider_id", lambda: "no_reader")        # a slicer plugin without a reader
    assert isinstance(slicing.get_format_provider(), LaminusFormatProvider)
    monkeypatch.setattr(slicing, "default_provider_id", lambda: None)               # none/ambiguous: still never None
    assert isinstance(slicing.get_format_provider(), LaminusFormatProvider)
