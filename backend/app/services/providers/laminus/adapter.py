"""Laminus adapter for SlicingProvider. Owns the base URL, per-call timeouts and the slice poll loop
(defaults: 630s client timeout, 620s poll ceiling; both are Laminus plugin settings, BIZ-288)."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from .sidecar_client import (
    DEFAULT_POLL_TIMEOUT_S, DEFAULT_REQUEST_TIMEOUT_S, LaminusSidecarClient, SidecarError, SidecarNotReady,
)
from ..slicing import (
    Catalog,
    MachineCandidate,
    NozzleVariantOption,
    Preset,
    SliceSpec,
    SlicingProvider,
    SlicingProviderError,
    SlicingProviderNotReady,
)


def _preset(raw: dict) -> Preset:
    return Preset(
        ref=raw.get("uuid") or "",
        name=raw.get("name") or "",
        compatible_printers=list(raw.get("compatible_printers") or []),
        raw=raw,
        height_mm=float(raw["bed_size_z"]) if isinstance(raw.get("bed_size_z"), (int, float)) and raw["bed_size_z"] > 0 else None,
    )


# OrcaSlicer's vendor-neutral preset library: its universal presets ("Generic PLA @System", ...) apply to every machine.
_SHARED_VENDORS = frozenset({"OrcaFilamentLibrary"})


def _vendor_dir(raw: dict) -> str | None:
    rel = raw.get("rel_path")
    return rel.split("/", 1)[0] if isinstance(rel, str) and rel else None


def _universal_applies(machine: dict | None, preset: dict) -> bool:
    """A preset with an empty `compatible_printers` is universal (OrcaSlicer's rule) *within its vendor bundle*, plus user presets
    and the shared library: Laminus loads every vendor bundle, the desktop app only the installed ones. Mirrors the sidecar's
    `machine_presets` rule. An unknown machine (not in the catalog) gets only user and shared-library presets."""
    vendor = _vendor_dir(preset)
    if preset.get("source") == "user" or vendor in _SHARED_VENDORS:
        return True
    if machine is None:
        return False
    return machine.get("source") == preset.get("source") and _vendor_dir(machine) == vendor


def _instantiable(raw: dict) -> bool:
    """Abstract bases (`instantiation: "false"`, e.g. fdm_filament_pla) are inheritance parents, not selectable presets."""
    return str(raw.get("instantiation", "true")).lower() != "false"


def laminus_compatible_presets(catalog: Catalog, machine_preset: str | None, kind: str) -> list[Preset]:
    """Presets of `kind` usable with `machine_preset`: named in `compatible_printers`, or universal (empty list, see
    `_universal_applies`). One preset per name, the last (user) wins, as the sidecar does. Pure function of a (cached) catalog."""
    if not machine_preset:
        return []
    machine = next((m.raw for m in catalog.machines if m.name == machine_preset), None)
    out: dict[str, Preset] = {}
    for p in catalog.presets_of(kind):
        if not _instantiable(p.raw):
            continue
        ok = machine_preset in p.compatible_printers if p.compatible_printers else _universal_applies(machine, p.raw)
        if ok:
            out.pop(p.name, None)     # re-insert so a later duplicate (user over system) keeps the later position too
            out[p.name] = p
    return list(out.values())


def catalog_from_legacy(raw: dict) -> Catalog:
    return Catalog(
        machines=[_preset(m) for m in raw.get("machine", [])],
        processes=[_preset(p) for p in raw.get("process", [])],
        filaments=[_preset(f) for f in raw.get("filament", [])],
        raw=raw,
    )


class LaminusSlicingProvider(SlicingProvider):
    PREPARED_PROJECT = True
    TOOL_MAPPING = True
    SUGGEST_PROFILES = True

    def __init__(self, url: str, *, request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S,
                 poll_timeout_s: float = DEFAULT_POLL_TIMEOUT_S) -> None:
        self._url = url
        self._request_timeout_s = request_timeout_s
        self._poll_timeout_s = poll_timeout_s

    def apply_tool_mapping(self, source_3mf: Path, *, tool_index: int | None = None,
                           filament_map: list[dict] | None = None) -> None:
        if tool_index is not None and filament_map:
            raise SlicingProviderError("tool_index and filament_map are mutually exclusive")
        if tool_index is None and not filament_map:
            return
        from ....plugins._protocols.three_mf.remap import remap_3mf      # the Orca paint_color codec lives in Themis for now (BIZ-248)
        remap_3mf(source_3mf, tool_index=tool_index, filament_map=filament_map)

    @property
    def identity(self) -> str:
        return self._url

    def _client(self, timeout: float | None = None) -> LaminusSidecarClient:
        return LaminusSidecarClient(self._url, timeout=self._request_timeout_s if timeout is None else timeout)

    def health(self, timeout: float | None = None) -> dict:
        try:
            return self._client(timeout).health()
        except SidecarNotReady as e:
            raise SlicingProviderNotReady(str(e)) from e
        except SidecarError as e:
            raise SlicingProviderError(str(e)) from e

    def catalog_health(self, timeout: float = 5.0) -> dict:
        try:
            return self._client().catalog_state(timeout)
        except SidecarError as e:
            raise SlicingProviderError(str(e)) from e

    def request_catalog_rebuild(self, timeout: float = 10.0) -> None:
        try:
            self._client().request_catalog_rebuild(timeout)
        except SidecarError as e:
            raise SlicingProviderError(str(e)) from e

    def get_catalog(self) -> Catalog:
        try:
            return catalog_from_legacy(self._client().get_catalog())
        except SidecarError as e:
            raise SlicingProviderError(str(e)) from e

    def suggest_machines(self, manufacturer: str, model: str, model_key: str | None = None) -> list[MachineCandidate]:
        try:
            raw = self._client(15).suggest_machines(manufacturer, model, model_key)
        except SidecarError as e:
            raise SlicingProviderError(str(e)) from e
        return [MachineCandidate(name=c.get("name") or "", nozzle_diameter_mm=c.get("nozzle_diameter_mm"),
                                 flow=c.get("flow") or "standard", ref=c.get("ref") or "",
                                 confidence=float(c.get("confidence") or 0.0), match_reason=c.get("match_reason") or "")
                for c in raw if c.get("name")]

    def nozzle_variants(self, manufacturer: str, model: str, model_key: str | None = None) -> list[NozzleVariantOption]:
        try:
            raw = self._client(15).model_variants(manufacturer, model, model_key)
        except SidecarError as e:
            raise SlicingProviderError(str(e)) from e
        return [NozzleVariantOption(name=v.get("name") or "", nozzle_diameter_mm=v.get("nozzle_diameter_mm"),
                                    flow=v.get("flow") or "standard", ref=v.get("ref") or "",
                                    is_default_guess=bool(v.get("is_default_guess")))
                for v in raw if v.get("name")]

    def compatible_presets(self, catalog: Catalog, machine_preset: str | None, kind: str) -> list[Preset]:
        return laminus_compatible_presets(catalog, machine_preset, kind)

    def machine_presets(self, machine_ref: str, kind: str) -> list[dict]:
        """Laminus's own compatibility answer for one machine (BIZ-293); raw preset dicts."""
        try:
            return self._client(15).machine_presets(machine_ref, kind)
        except SidecarError as e:
            raise SlicingProviderError(str(e)) from e

    def merged_config(
        self, machine_ref: str, process_ref: str, filament_refs: list[str], timeout: float | None = None,
    ) -> dict:
        try:
            return self._client(timeout).get_merged_config(machine_ref, process_ref, filament_refs)
        except SidecarError as e:
            raise SlicingProviderError(str(e)) from e

    def slice(self, spec: SliceSpec, output_dir: Path, *, should_stop: "Callable[[], bool] | None" = None) -> str:
        """`should_stop` (Laminus only) is checked between status polls; the wait then ends with a `SidecarCancelled` cause."""
        client = self._client()
        try:
            if spec.prepared:
                job_id = client.slice_prepared(spec.source_file, spec.plate, export_3mf=spec.export_3mf)
            else:
                job_id = client.slice_start(
                    spec.source_file, spec.machine_ref, spec.process_ref, spec.filament_refs,
                    spec.plate, export_3mf=spec.export_3mf,
                    extra_config=spec.extra_config or None,
                )
            status = client.poll_status(job_id, timeout=self._poll_timeout_s, should_stop=should_stop)
            return str(client.download(job_id, output_dir / status["artifact"]["name"]))
        except SidecarError as e:
            raise SlicingProviderError(str(e)) from e
