"""Neutral Themis<->slicer contract (BIZ-248). `gcode.produce` selection is wired into the queue claim (`resolve_work` via
`services/slice_resolution.py`, BIZ-291); `3mf.construct` backs project generation (`resolve_construct`, BIZ-296);
`GcodeProducer.produce()` is not wired yet.

Spec: docs/architecture/laminus-contract.md. Two capabilities, both sync (same rule as `SlicingProvider`: call from a
worker thread, never the event loop):

- `3mf.construct` (exclusive, one active): arrange/combine 3MF/STL inputs into a 3MF project  -> `ProjectConstructor`
- `gcode.produce` (choose-one, many): turn a model input into G-code for a target printer     -> `GcodeProducer`

Pre-sliced G-code is pass-through and needs NO provider (`resolve_work`). Core imports these names; only adapter
packages implement them. Nothing here names a vendor.
"""
from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, get_args

from ...closed_values import coerce_closed

CAP_3MF_CONSTRUCT = "3mf.construct"
CAP_GCODE_PRODUCE = "gcode.produce"

DEFAULT_HEALTH_TIMEOUT_S = 2.0       # queue preflight (unchanged from SlicingProvider)
DEFAULT_PRODUCE_TIMEOUT_S = 630.0    # one produce()/construct() call, incl. its internal polling (unchanged)


class InputKind(StrEnum):
    """What a provider may be handed. G-code kinds are listed for the resolver only; no provider accepts them."""
    MODEL_3MF = "model_3mf"      # unsliced project (Orca/Bambu 3MF layout)
    STL = "stl"
    GCODE = "gcode"              # pre-sliced: pass-through
    GCODE_3MF = "gcode_3mf"      # sliced archive: pass-through


class ArtifactKind(StrEnum):
    PROJECT_3MF = "project_3mf"  # construct output
    GCODE = "gcode"              # produce output
    GCODE_3MF = "gcode_3mf"      # produce output with embedded plate data/thumbnails


MODEL_INPUTS = frozenset({InputKind.MODEL_3MF, InputKind.STL})
PASS_THROUGH_INPUTS = frozenset({InputKind.GCODE, InputKind.GCODE_3MF})


# ── identity, health, errors ──────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ProviderIdentity:
    """`provider_id` is the stable registry/plugin id (never a URL); `version` the adapter/contract build.
    `engine_id`/`engine_version` identify the slicing engine actually used (e.g. family + pinned release); None when the
    provider cannot say. `build` is the finer engine build hash. None of these are in the slice-cache key (it must be
    computable while the engine is down); they feed the staleness fingerprint instead (docs/architecture/laminus-contract.md §7)."""
    provider_id: str
    version: str
    engine_id: str | None = None
    engine_version: str | None = None
    build: str | None = None


class Readiness(StrEnum):
    READY = "ready"
    NOT_READY = "not_ready"        # answered, cannot work yet (starting, building its catalog)
    UNREACHABLE = "unreachable"    # no answer (network, not configured)


@dataclass(frozen=True)
class ProviderStatus:
    state: Readiness
    identity: ProviderIdentity | None = None
    detail: str = ""

    @property
    def ready(self) -> bool:
        return self.state is Readiness.READY


class ErrorCode(StrEnum):
    NOT_READY = "not_ready"
    UNREACHABLE = "unreachable"
    UNSUPPORTED_INPUT = "unsupported_input"      # kind this provider never accepts
    UNSUPPORTED_TARGET = "unsupported_target"    # cannot serve this printer model/bed
    INVALID_SETTINGS = "invalid_settings"        # unknown profile/key, value out of range
    FAILED = "failed"                            # engine ran and failed (slice error)
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class ProviderError(Exception):
    """Neutral provider failure. Core branches on `code`, never on message text or a vendor exception type."""

    def __init__(self, code: ErrorCode, message: str = "") -> None:
        super().__init__(code, message)
        self.code = code
        self.message = message

    def __str__(self) -> str:
        return f"{self.code.value}: {self.message}" if self.message else self.code.value


class NothingFits(ProviderError):
    """`next_plate`: no remaining part fits the target bed (a pool skip, never a failure)."""

    def __init__(self, message: str = "") -> None:
        super().__init__(ErrorCode.UNSUPPORTED_TARGET, message)


class CancelToken:
    """Cooperative cancellation. Core sets it (job cancelled / printer stopped); providers poll `cancelled` between
    network round-trips, abort the remote work best-effort, delete partial output and raise
    `ProviderError(ErrorCode.CANCELLED)`."""

    def __init__(self) -> None:
        self._set = False

    def cancel(self) -> None:
        self._set = True

    @property
    def cancelled(self) -> bool:
        return self._set


# ── targets, settings, requests, results ──────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class PlateManifest:
    """Per plate of a constructed project: how many instances came from each `ConstructRequest.inputs` index
    (`plates[plate_number][input_index] = count`), and per input how many instances were requested (qty × parts per copy)."""
    plates: Mapping[int, Mapping[int, int]]
    requested: Mapping[int, int] = field(default_factory=dict[int, int])


@dataclass(frozen=True)
class TargetPrinter:
    """Construction/production target. Decision: BOTH. `bed_mm` (x, y, z) is always supplied by Themis (from the model
    registry entry, or the user's value for a custom model) so a provider never looks a model up. `model_uuid` is the core
    printer-model UUID (BIZ-262); it is None only for printer-less work (e.g. packing a library project by bed size)."""
    bed_mm: tuple[float, float, float]
    model_uuid: str | None = None
    toolheads: int = 1
    # The provider's machine profile for this printer, resolved by Themis from the model mapping + nozzle variant (BIZ-294). None for
    # printer-less work or an unmapped model/variant (which makes the provider ineligible before produce() is reached).
    machine_profile: str | None = None

    nozzle_sizes_mm: tuple[float, ...] = ()


@dataclass(frozen=True)
class FilamentChoice:
    """One model-filament slot. `profile` is the provider-advertised filament profile NAME (see `Profile`), chosen by
    Themis from inventory `profile_links`; None = provider default for `material`."""
    slot: int
    material: str
    profile: str | None = None
    color_hex: str | None = None     # preview only; never affects output, so never in the cache key


@dataclass(frozen=True)
class SliceSettings:
    """Themis-owned neutral settings (decision A). Everything here is persisted by Themis on the job/printer config and
    is a plain value: profile NAMES (resolved to provider refs at call time), neutral filament choices, and `overrides`
    limited to keys the provider advertises through `curated_settings()`."""
    process_profile: str | None = None
    filaments: tuple[FilamentChoice, ...] = ()
    overrides: Mapping[str, str] = field(default_factory=dict[str, str])
    tool_index: int | None = None
    filament_map: tuple[tuple[int, int], ...] | None = None   # (model_filament 1-based, tool_index 0-based)
    plate_type: str | None = None    # the printer's build-plate type (neutral; not an override); None = machine default
    # The printer's own curated overrides: the LOWEST precedence. The provider merges, highest first: `overrides` (the job's) >
    # the project file's own preset changes (re-applied onto this target's preset, when the provider can read them) >
    # `printer_overrides`. Pre-sliced input never carries either.
    printer_overrides: Mapping[str, str] = field(default_factory=dict[str, str])

    def fingerprint(self) -> str:
        return _sha({
            **({"printer_overrides": dict(self.printer_overrides)} if self.printer_overrides else {}),
            "process_profile": self.process_profile,
            "plate_type": self.plate_type,
            "filaments": [[f.slot, f.material, f.profile] for f in self.filaments],   # colour excluded
            "overrides": dict(self.overrides),
            "tool_index": self.tool_index,
            "filament_map": [list(p) for p in self.filament_map] if self.filament_map else None,
        })


def _sha(payload: dict[str, Any]) -> str:
    """Stable digest of a JSON-able payload (key order irrelevant)."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


@dataclass(frozen=True)
class Profile:
    """A named, provider-advertised choice (process or filament profile). `compatible_models` are core model UUIDs the
    provider says it fits; empty = unrestricted."""
    name: str
    kind: str                         # "process" | "filament"
    compatible_models: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConstructInput:
    """One model to place: `quantity` copies of the file at `path`. `ref` (required) is a caller-stable id, unique within one
    request (Themis: the library file id); a provider uses it to tell same-named models apart."""
    path: Path
    quantity: int
    ref: str
    # BIZ-356: which part of a 3MF this input is (None = the whole model / an STL), and how its copies are placed:
    # "split" (default) | "together" (each copy whole on one plate) | "solo" (each instance alone on its plate).
    object_id: str | None = None
    plate: int | None = None
    rule: str = "split"


@dataclass(frozen=True)
class ModelObject:
    """One object of a 3MF, as a provider lists it (BIZ-356)."""
    id: str
    name: str
    instances: int = 1


@dataclass(frozen=True)
class ConstructRequest:
    inputs: tuple[ConstructInput, ...]   # accepted kinds: the provider's `accepted_inputs` (MODEL_3MF, STL at most)
    target: TargetPrinter


@dataclass(frozen=True)
class ProduceRequest:
    source: Path                      # accepted: MODEL_3MF, STL (never G-code)
    input_kind: InputKind
    plate: int
    target: TargetPrinter
    settings: SliceSettings = field(default_factory=SliceSettings)
    want: ArtifactKind = ArtifactKind.GCODE
    pin_engine_version: str | None = None    # None = provider's current engine


@dataclass(frozen=True)
class Artifact:
    path: Path
    kind: ArtifactKind
    produced_by: ProviderIdentity
    warnings: tuple[str, ...] = ()


# ── neutral inspection DTOs (BIZ-259 decision; offline FormatProvider is BIZ-281) ─────────────────────────────────

@dataclass(frozen=True)
class PlateEstimate:
    grams: float | None = None
    seconds: int | None = None
    per_extruder_grams: tuple[float, ...] | None = None


@dataclass(frozen=True)
class PlateBed:
    """Printable bed in mm. `origin_x/origin_y`: where the slicer's (0,0) sits, in mm from the bed's front-left corner
    (the plate map's `bed.origin`)."""
    width: float
    depth: float
    origin_x: float = 0.0
    origin_y: float = 0.0


@dataclass(frozen=True)
class PlateObject:
    """One labelled object on a sliced plate (BIZ-404). `label` is opaque and slicer-owned (unique within the plate);
    `polygon` is its footprint in slicer bed mm, or None when the artifact names the object but not where it is."""
    label: str
    polygon: tuple[tuple[float, float], ...] | None = None


@dataclass(frozen=True)
class PlateObjects:
    """Labels + footprints of one sliced plate: geometry only. Nothing here links an object to a part."""
    bed: PlateBed | None
    objects: tuple[PlateObject, ...]

    def to_json(self) -> dict[str, Any]:
        """The plate-map input shape (`services/plate_map.py`), minus states."""
        bed = None if self.bed is None else {
            "width": self.bed.width, "depth": self.bed.depth,
            "origin": {"x": self.bed.origin_x, "y": self.bed.origin_y}}
        return {"bed": bed, "objects": [
            {"label": o.label,
             "footprint": None if o.polygon is None else {"polygon": [[x, y] for x, y in o.polygon]}}
            for o in self.objects]}


@dataclass(frozen=True)
class SettingChange:
    key: str
    from_value: str      # serialized as "from"
    to_value: str        # serialized as "to"


@dataclass(frozen=True)
class SlotWarning:
    used_slots: int
    printer_slots: int


@dataclass(frozen=True)
class SettingTranslation:
    """A setting from the uploaded project file that the provider rewrote before slicing: `action` is rename / map / clamp / drop
    (a drop has no `to_key` / `to_value`)."""
    key: str
    action: str
    from_value: str
    to_key: str | None
    to_value: str | None


@dataclass(frozen=True)
class OverrideInspection:
    has_embedded_settings: bool = False
    setting_changes: tuple[SettingChange, ...] = ()
    slot_warning: SlotWarning | None = None
    translations: tuple[SettingTranslation, ...] = ()   # the provider's rewrites of the file's own settings (BIZ-385)

    @property
    def has_findings(self) -> bool:
        """Something the person should decide on before submitting. `translations` are informational (the provider applies
        them automatically every time), so a file they touch doesn't, on its own, make an API client stop and ask."""
        return bool(self.setting_changes or self.slot_warning)


OverrideKind = Literal["bool", "enum", "text"]
OVERRIDE_KINDS: tuple[str, ...] = get_args(OverrideKind)


@dataclass(frozen=True)
class CuratedSetting:
    """A setting a job or printer may override. `kind` is a UI hint ("bool" | "enum" | "text"); `options` are the provider's
    accepted values for "bool"/"enum" (empty = free text)."""
    key: str
    label: str
    kind: OverrideKind = "text"
    options: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", coerce_closed(self.kind, OVERRIDE_KINDS, "text", what="curated setting kind"))


# ── provider ABCs ─────────────────────────────────────────────────────────────────────────────────────────────────

class _Provider(ABC):
    @property
    @abstractmethod
    def identity(self) -> ProviderIdentity:
        """Cheap and local (no network): who this is. `engine_*` may be filled in by `status()` once the server answers."""

    @abstractmethod
    def status(self, timeout: float | None = DEFAULT_HEALTH_TIMEOUT_S) -> ProviderStatus:
        """Never raises for 'not usable': returns NOT_READY / UNREACHABLE. Queue preflight calls this."""


class ProjectConstructor(_Provider):
    """`3mf.construct`. One active provider. Preserving plates, instances, modifiers, painted supports and per-object
    settings across `construct` is a provider guarantee; an operation it cannot preserve must raise UNSUPPORTED_INPUT."""
    accepted_inputs: frozenset[InputKind] = frozenset({InputKind.MODEL_3MF, InputKind.STL})

    @abstractmethod
    def construct(self, request: ConstructRequest, output_dir: Path, *, timeout: float = DEFAULT_PRODUCE_TIMEOUT_S,
                  cancel: CancelToken | None = None) -> Artifact:
        """Writes one `PROJECT_3MF` into `output_dir`. Raises ProviderError."""

    def next_plate(self, request: ConstructRequest, output_dir: Path, *, max_parts: int | None = None,
                   timeout: float = DEFAULT_PRODUCE_TIMEOUT_S, cancel: CancelToken | None = None) -> "tuple[Artifact, dict[int, int]]":
        """BIZ-362 pools: the single fullest plate `request.target` can print from `request.inputs` (the remaining parts), and how
        many instances of each input it took ({input index: instances}). Raises `NothingFits` when nothing fits that bed."""
        raise ProviderError(ErrorCode.UNSUPPORTED_INPUT, f"{type(self).__name__} cannot pack a next plate")

    def measure(self, path: Path, selection: "list[dict[str, Any]]") -> "list[tuple[float, float, float] | None]":
        """BIZ-363: the size (x, y, z mm) of each selected part of `path`: `{}` the whole file / an STL, `{"object_id": id}` one
        placed instance of an object, `{"plate": n}` a plate as authored. None for a part it can't measure. Default: unsupported."""
        raise ProviderError(ErrorCode.UNSUPPORTED_INPUT, f"{type(self).__name__} cannot measure parts")

    def list_objects(self, model_3mf: Path) -> "list[ModelObject]":
        """The objects of a 3MF, for picking project items (BIZ-356). Raises ProviderError when the provider can't read it."""
        raise ProviderError(ErrorCode.UNSUPPORTED_INPUT, f"{type(self).__name__} cannot list 3MF objects")

    def plate_manifest(self, project_3mf: Path) -> "PlateManifest | None":
        """What `construct` put on each plate of `project_3mf` (BIZ-359), or None when this provider (or this file) reports none.
        Local, blocking file read; never raises for an unreadable file."""
        return None


class GcodeProducer(_Provider):
    """`gcode.produce`. Many may be enabled; Themis picks one per (model input, target printer) via `resolve_work`."""
    accepted_inputs: frozenset[InputKind] = frozenset({InputKind.MODEL_3MF, InputKind.STL})
    output_kinds: frozenset[ArtifactKind] = frozenset({ArtifactKind.GCODE})

    @abstractmethod
    def supports_target(self, target: TargetPrinter) -> bool:
        """Local/cached decision (no network): can this provider produce for this printer model/bed?"""

    @abstractmethod
    def profiles(self, kind: str, target: TargetPrinter) -> Sequence[Profile]:
        """Profiles of `kind` usable for `target` (replaces `compatible_presets` for the neutral path)."""

    @abstractmethod
    def curated_settings(self) -> tuple[CuratedSetting, ...]:
        """The only keys `SliceSettings.overrides` may carry."""

    @abstractmethod
    def produce(self, request: ProduceRequest, output_dir: Path, *, timeout: float = DEFAULT_PRODUCE_TIMEOUT_S,
                cancel: CancelToken | None = None) -> Artifact:
        """Writes one artifact of `request.want` into `output_dir`. Raises ProviderError (TIMEOUT / CANCELLED included)."""


# ── queue-pull resolution (pure; reference implementation of the spec table) ─────────────────────────────────────

class Action(StrEnum):
    PASS_THROUGH = "pass_through"   # dispatch as-is; no provider touched
    PRODUCE = "produce"             # produce with `provider_id`
    PROCEED = "proceed"             # construct with `provider_id` (3mf.construct has no produce step)
    BLOCKED = "blocked"             # job stays queued/blocked for this printer; `reason` says why


class Reason(StrEnum):
    NONE = ""
    MODEL_INELIGIBLE = "model_ineligible"          # G-code not eligible for this printer model
    ELIGIBILITY_UNKNOWN = "eligibility_unknown"    # legacy G-code with no recorded models (never a match)
    NO_PROVIDER = "no_provider"                    # nothing enabled, or none supports this input+printer
    PREFERENCE_DORMANT = "preference_dormant"      # preferred provider disabled/removed
    PREFERENCE_INELIGIBLE = "preference_ineligible"
    PREFERENCE_UNAVAILABLE = "preference_unavailable"   # preferred provider not READY: wait, never fall back
    DEFAULT_UNAVAILABLE = "default_unavailable"    # also used by resolve_construct for its one active provider
    DEFAULT_INELIGIBLE = "default_ineligible"


@dataclass(frozen=True)
class WorkOutcome:
    action: Action
    provider_id: str | None = None
    reason: Reason = Reason.NONE


@dataclass(frozen=True)
class WorkItem:
    input_kind: InputKind
    gcode_models: frozenset[str] | None = None   # pass-through only: eligible model UUIDs; None/empty = unknown
    output_kind: ArtifactKind = ArtifactKind.GCODE


def _eligible(p: GcodeProducer, item: WorkItem, target: TargetPrinter) -> bool:
    return item.input_kind in p.accepted_inputs and item.output_kind in p.output_kinds and p.supports_target(target)


def resolve_work(
    item: WorkItem, target: TargetPrinter, providers: Mapping[str, GcodeProducer],
    status: Mapping[str, ProviderStatus], *, preferred: str | None = None, default: str | None = None,
) -> WorkOutcome:
    """One printer pulling one job. `providers` = the ENABLED gcode.produce providers; `status` their latest readiness
    (checked by the caller, outside this pure function). Order: pass-through, preference, default, else blocked. An
    explicit preference that is dormant/ineligible/unavailable blocks; it never falls back (BIZ-250)."""
    if item.input_kind in PASS_THROUGH_INPUTS:
        if not item.gcode_models:
            return WorkOutcome(Action.BLOCKED, reason=Reason.ELIGIBILITY_UNKNOWN)
        if target.model_uuid not in item.gcode_models:
            return WorkOutcome(Action.BLOCKED, reason=Reason.MODEL_INELIGIBLE)
        return WorkOutcome(Action.PASS_THROUGH)
    if not providers:
        return WorkOutcome(Action.BLOCKED, reason=Reason.NO_PROVIDER)

    def ready(pid: str) -> bool:
        st = status.get(pid)
        return st is not None and st.ready

    if preferred is not None:
        p = providers.get(preferred)
        if p is None:
            return WorkOutcome(Action.BLOCKED, preferred, Reason.PREFERENCE_DORMANT)
        if not _eligible(p, item, target):
            return WorkOutcome(Action.BLOCKED, preferred, Reason.PREFERENCE_INELIGIBLE)
        if not ready(preferred):
            return WorkOutcome(Action.BLOCKED, preferred, Reason.PREFERENCE_UNAVAILABLE)
        return WorkOutcome(Action.PRODUCE, preferred)
    if default is None:
        return WorkOutcome(Action.BLOCKED, reason=Reason.NO_PROVIDER)
    p = providers.get(default)
    if p is None:
        return WorkOutcome(Action.BLOCKED, default, Reason.DEFAULT_UNAVAILABLE)
    if not _eligible(p, item, target):
        return WorkOutcome(Action.BLOCKED, default, Reason.DEFAULT_INELIGIBLE)
    if not ready(default):
        return WorkOutcome(Action.BLOCKED, default, Reason.DEFAULT_UNAVAILABLE)
    return WorkOutcome(Action.PRODUCE, default)


def resolve_job(
    item: WorkItem, targets: Mapping[str, TargetPrinter], providers: Mapping[str, GcodeProducer],
    status: Mapping[str, ProviderStatus], *, preferred: Mapping[str, str | None] | None = None, default: str | None = None,
) -> dict[str, WorkOutcome]:
    """Multiple target printers: each is resolved independently (own model, own preference). The job is claimable by
    any printer whose outcome is not BLOCKED; one blocked printer never blocks the others."""
    preferred = preferred or {}
    return {pid: resolve_work(item, t, providers, status, preferred=preferred.get(pid), default=default)
            for pid, t in targets.items()}


def resolve_construct(active: ProjectConstructor | None, status: ProviderStatus | None) -> WorkOutcome:
    """`3mf.construct` is exclusive: the one active provider or blocked (no fallback, no preference)."""
    if active is None:
        return WorkOutcome(Action.BLOCKED, reason=Reason.NO_PROVIDER)
    if status is None or not status.ready:
        return WorkOutcome(Action.BLOCKED, active.identity.provider_id, Reason.DEFAULT_UNAVAILABLE)
    return WorkOutcome(Action.PROCEED, active.identity.provider_id)
