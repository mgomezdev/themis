# Provider interfaces: slicing and filament inventory

Themis core never talks to Laminus (slicing) or to an inventory system (Spoolman, Local inventory...) directly.
Slicing goes through `backend/app/services/providers/slicing.py` (an ABC, capability flags, a registry + accessor, the
same pattern as `AbstractPrinterClient`, see `printer-interface.md`). **Filament inventory is a core capability** (`inventory.filament` v1, BIZ-202):
the ABC and DTOs live in `backend/app/plugins/capabilities/filament_inventory.py`, every inventory system is a plugin
(`backend/app/plugins/<id>/`), and core reaches the active one only through the plugin host
(`backend/app/services/inventory/`).

```
core (queue_engine, routes, services)
        │  neutral DTOs + ABC methods only
        ▼
providers/slicing.py                     app/services/inventory/*  →  plugins/host.py  (host.call: contained, capability-gated)
  SlicingProvider (sync)                        │ the active filament_inventory plugin
  Catalog / Preset / SliceSpec                  ▼
        │ registry                       plugins/capabilities/filament_inventory.py   FilamentInventoryProvider (async)
        ▼                                  InvMaterial / InvSpool, capabilities
providers/laminus/                              │ registry (plugins/__init__.py)
  adapter.py  LaminusSlicingProvider            ▼
  sidecar_client.py  (httpx)             plugins/spoolman/   provider.py  client.py (httpx)  labels.py  settings.py
  gcode.py overrides.py
```

**Scope.** Laminus keeps its `/api/v1/laminus/*` paths and response shapes. Legacy `/api/v1/spoolman/*` and
`/api/v1/settings/spoolman*` aliases are supplied by the bundled Spoolman plugin; provider-neutral integrations should use
`/api/v1/inventory/*`. Provider-issued IDs are opaque references: pass them back to the provider-facing API that returned them.

## The boundary (enforced)

`backend/tests/test_provider_boundary.py` walks every module under `app/` and fails if code outside the relevant adapter
boundaries imports an adapter-internal module (the sidecar client, the Spoolman
client, the Orca override/gcode/preset logic, or their old `app/services/*` paths), names a vendor symbol
(`LaminusSidecarClient`, `SidecarError`, `parse_gcode_estimates`), or imports
`httpx` without being on the `HTTPX_ALLOWED` list (printers, webhooks, notifications, camera, discovery).
Slicing adapters are registered through `services/providers/slicing.py`; inventory is accessed through
`services/inventory/provider.py` and the plugin host. Import neutral contracts from their contract modules, not a concrete adapter.

## Filament inventory provider methods and HTTP routes

The core capability ID is `inventory.filament` v1. A provider does **not** implement HTTP endpoints to claim this capability: it implements the async Python contract below. The core `/api/v1/inventory/*` routes call the currently selected provider. Routers in `Provide.routers` are optional additions, not the required capability surface.

`plugins/capabilities/filament_inventory.py` (spec: Linear "Plugin architecture — design spec" §3.2). Core and the frontend only
see the neutral DTOs and branch on **capabilities**, never on a plugin id.

| Method | Returns | Notes |
|---|---|---|
| `test_connection()` | `dict` | Spoolman: `GET /api/v1/info`. |
| `list_materials()` / `list_spools()` | `list[InvMaterial]` / `list[InvSpool]` | Routes batch: **one call per request** (queue/jobs preflight). |
| `get_spool(ref)` | `InvSpool \| None` | `None` = not found (404). Used by the print-start snapshot (and the deferred completion path). |
| `set_remaining(ref, grams)` | `None` | `WRITE_WEIGHT`. **Absolute**, never a delta (D6): re-sending is harmless. Spoolman: `PATCH /spool/{id} {remaining_weight}` (`protocol_verification/test_spoolman_weight.py`). |
| `set_profile_links(material_ref, links)` | `InvMaterial` | `PROFILE_LINKS_WRITE`. `{orca printer preset: [orca filament presets]}`. |
| `create_material(MaterialDraft)` / `update_material(ref, patch)` / `archive_material(ref, archived=True)` | `InvMaterial` | `MANAGE_MATERIALS`. Patch keys ⊆ `MATERIAL_FIELDS` (name, material, color_hex, vendor, density, diameter). Archive is reversible; `list_materials` still returns archived ones (`archived=True`), core hides them unless `include_archived`. |
| `create_spool(SpoolDraft)` / `update_spool(ref, patch)` / `archive_spool(ref, archived=True)` | `InvSpool` | `MANAGE_SPOOLS`. Patch keys ⊆ `SPOOL_FIELDS` (label, location); weight has its own absolute `set_remaining`. `remaining_g` defaults to `initial_g`. Errors: `InventoryProviderError` status 404 (unknown ref) / 422 (invalid). |
| `parse_label(text)` / `spool_url(ref)` | `ref \| None` / `url \| None` | `LABEL_SCAN` / optional deep link. |
| `find_spool_by_tag(uid)` / `link_tag(ref, uid)` | `ref \| None` / `None` | `TAG_LINKS`. An NFC tag's serial number, upper-case hex without separators (core normalises it). A spool has any number of tags, a tag one spool: linking moves it. 404 = unknown spool. Spoolman: `extra.card_uids`, the format of the Snapmaker U1 extended firmware (`plugins/spoolman/tags.py`; the field is created when missing). |
| `parse_material_label(text)` | `ref \| None` | Optional, ungated (base: None): the material a link names, e.g. a filament page. Asked only when `parse_label` finds no spool. |

Capabilities (`frozenset` class attr; the manifest declares the same set): `TRACKS_WEIGHT`, `WRITE_WEIGHT`,
`PROFILE_LINKS_READ`, `PROFILE_LINKS_WRITE`, `LABEL_SCAN`, `TAG_LINKS`, `REMOTE` (remote availability, sync loop, offline cache and disconnect handling), `MANAGE_MATERIALS`, `MANAGE_SPOOLS` (the provider owns its library; a provider without them is still valid — its library is managed in the external system).
Optional methods raise `NotSupported(capability)` by default; callers check `host.has("inventory.filament", flag)` first.

### The verified contract (BIZ-247)

The method↔flag map is machine-readable: `OPTIONAL_METHODS` in `filament_inventory.py` maps **every optional method to exactly one flag**
(`set_remaining`→`WRITE_WEIGHT`, `set_profile_links`→`PROFILE_LINKS_WRITE`, `create/update/archive_material`→`MANAGE_MATERIALS`,
`create/update/archive_spool`→`MANAGE_SPOOLS`, `parse_label`→`LABEL_SCAN`, `find_spool_by_tag/link_tag`→`TAG_LINKS`); `DATA_FLAGS` (`TRACKS_WEIGHT`, `PROFILE_LINKS_READ`, `REMOTE`)
gate data / treatment, not a method. `contract_violations(provider)` reports a provider that **claims a flag without implementing its
method**, implements a method **without claiming the flag**, or claims an unknown flag; a provider that simply doesn't advertise an
optional method is valid.

`tests/plugins/test_filament_inventory_contract.py` runs the same suite against an in-memory fake, a fake library provider, **Spoolman**
and **Local inventory**: DTO shape and string refs, claimed flag ⇒ the gated call works / unclaimed ⇒ `NotSupported(flag)`,
`contract_violations == []`, neutral `InventoryProviderError(code, status)` mapping, and secret redaction at the real exits (`plugin_host.call` → `CallResult.error`, `describe_failure`, persisted plugin state: a provider may echo
its key in an exception — the **host is the redaction boundary**, the provider is not). `tests/test_no_provider_in_core.py` (textual scan, both plugin
ids) proves core names neither plugin; `tests/test_provider_boundary.py` proves core reaches past the Spoolman adapter package nowhere.

DTOs: `InvMaterial(ref, name, material, color_hex "#RRGGBB", vendor, density, diameter, nozzle_temp_c, profile_links, raw)`,
`InvSpool(ref, material_ref, material, remaining_g, location, label, archived, raw)`. `InvMaterial.material` is the **base type** only and
`InvMaterial.subtype` the variant (`standard` for plain, `plus`, `silk`, `cf`…; `None` only when the type is `None`): each provider
splits and joins its own strings (Spoolman: `split_type` on its single `material` text; Local: two columns). `MaterialDraft`/`MATERIAL_FIELDS`
carry `subtype` too. Refs are strings. `raw` is
provider-private (the plugin's own alias routes relay it); core code never reads it and the neutral API never serialises it.
**Deduction model (BIZ-218).** Provider I/O never runs on the queue loop. At print *start* (after the `printing` commit) a host task
records `job_spool_snapshots` (the spool's weight: newest pending outbox target → live `get_spool` → `missing`). At *completion*
(queue or `complete-manually`) the transaction enqueues an **absolute** `inventory_pending_writes` row `target = max(0, pre − spent)`;
a host task flushes it with `set_remaining` (newest per spool; older rows → `superseded`; retried every sync-loop poll and via
`POST /inventory/pending-writes/flush`). No snapshot (job already printing at upgrade, manual completion) → the weight is read in a
host task at completion. A spool with no obtainable starting weight is **suspended** (`inventory_spool_status`): the write is skipped,
the job gets `deduction_skipped` + `deduction_note`, one `inventory.tracking_unavailable` event fires, later prints on it are skipped
and flagged, until a user corrects the weight (`resume-tracking` / `PUT …/remaining`) → `inventory.tracking_restored`.
**Conflict guard (BIZ-198).** Each row remembers `pre_weight_g`. Before a flush sends it, the spool's current weight is read: at the start
weight (or any earlier target of the same chain) → write; already at the target → mark `applied` without a write; anything else (±0.5 g)
means it was changed in the provider during the print, so the row is held as `conflict` (`inventory.weight_conflict` event) and later writes
for that spool wait. The user chooses (`POST /inventory/pending-writes/{id}/resolve-conflict`): `themis` (write the computed target),
`provider` (keep the provider's weight; the job is flagged `deduction_skipped`), `subtract` (write provider weight − the job's grams).
A hand-set weight supersedes a held conflict. A weight that cannot be read leaves the row `pending` and it is retried. A held row records
the chain's start weight (so `subtract` deducts every queued job), a resolved row is sent on its own before later rows (which are then
checked against the new weight), only the active provider's conflicts can be resolved, and a held conflict is never pruned.

**Offline behaviour (REMOTE providers, BIZ-219).** `read.py` persists each successful list to `inventory_cache` and answers an unreachable
provider from it (`stale`, `as_of`); effective remaining = newest pending outbox target, else the live/cached weight (preflight, low-stock
alerts, pickers). While unreachable the sync loop probes every poll; `state.disconnected_since` marks the start and, past the plugin's
`max_disconnect_minutes` (blank = never), one `inventory.disconnected` fires per outage; the next successful sync flushes the outbox and (if
alerted) emits `inventory.reconnected`. The print-start snapshot falls back to the cached weight when the provider is unreachable. Providers
that are not `REMOTE` have none of this.

Errors: `InventoryProviderError(message, code, status)` — `code` is the HTTP status string or the transport exception class name.

**Core access** is `app/services/inventory/`: `provider.py` (`active_provider()`, `has(cap)`, `require(cap)` → raises
`CapabilityUnavailable` → HTTP 409 `{"error": "capability_unavailable", "capability": "inventory.filament", "feature"}`, `call(method, …)` → the host's
contained `CallResult`), `read.py`, `alerts.py` (`spool.low`), `preflight.py` (`low_stock_warning`), `sync.py` (generic sync
loop + health in `plugin_configs.state`), `deduction.py` + `snapshots.py` + `outbox.py` + `tasks.py` (the deduction model below), `config.py`
(`inventory_config`: `deduct_on_complete` + low-stock thresholds, keys namespaced `"<provider>:<ref>"`).

**Profile links** are the one place Laminus and the inventory meet: Spoolman stores Orca preset names in `extra.orca_profiles`
(double-JSON-encoded). Only the Spoolman plugin encodes/decodes it; core reads `InvMaterial.profile_links` and writes via
`set_profile_links` (drift repair in `laminus.py` confirm-remap; the catalog drift check needs `PROFILE_LINKS_READ`).

### HTTP routes that use the provider

These are core routes, not routes a provider implements. The active `inventory.filament` provider is called underneath them. Requests require the corresponding `inventory:read` or `inventory:write` scope; feature-specific operations can return `409 capability_unavailable` when the provider lacks the needed feature.

| Route | Provider behavior used |
|---|---|
| `GET /api/v1/inventory/materials`, `GET /api/v1/inventory/spools` | `list_materials`, `list_spools` (plus `TRACKS_WEIGHT` / `PROFILE_LINKS_READ` data when declared). |
| `GET /api/v1/inventory/sync-status`, `POST /api/v1/inventory/sync-now` | Provider identity and `REMOTE` sync/health behavior. |
| `PATCH /api/v1/inventory/materials/{ref}/profile-links` | `set_profile_links`; requires `PROFILE_LINKS_WRITE`. |
| `POST/PATCH /api/v1/inventory/materials[/{ref}]`, `POST …/materials/{ref}/archive` | `create_material`, `update_material`, `archive_material`; requires `MANAGE_MATERIALS`. |
| `POST/PATCH /api/v1/inventory/spools[/{ref}]`, `POST …/spools/{ref}/archive` | `create_spool`, `update_spool`, `archive_spool`; requires `MANAGE_SPOOLS`. |
| `PUT /api/v1/inventory/spools/{ref}/remaining` | `set_remaining`; requires `WRITE_WEIGHT`. |
| `POST /api/v1/inventory/resolve-label` | `{spool_ref, material_ref}` from `parse_label`, else `parse_material_label` (both null: not a code of this provider); requires `LABEL_SCAN`. |
| `POST /api/v1/inventory/tags/resolve`, `POST /api/v1/inventory/spools/{ref}/tags` | `{uid, spool_ref}` from `find_spool_by_tag` / after `link_tag`; both take `{uid}`; require `TAG_LINKS`. |
| `GET/PUT /api/v1/inventory/settings` | Core inventory settings; weight deduction and low-stock settings require relevant weight support. |

`GET /api/v1/capabilities` reports provider selection and declared features; `PUT /api/v1/capabilities/{cap}/provider` selects an exclusive provider (settings scopes). The bundled `shared_router` optionally adds `GET/PUT /api/v1/capabilities/inventory.filament/low-stock`; it is not the inventory provider contract. See [plugin authoring](plugins.md#providing-filament-inventory-inventoryfilament) for a complete declaration example.

## `SlicingProvider` — sync

`providers/slicing.py`. Covers the Laminus sidecar surface plus the slicer-specific file-format knowledge.

| Method | Notes |
|---|---|
| `identity` (property) | Stable id (Laminus: the URL); keys the slice-cache fingerprint memo. |
| `health(timeout=None)` | Raises `SlicingProviderNotReady` (answered, can't slice yet) or `SlicingProviderError`. The queue's preflight reaches it through `GcodeProducer.status(2)` (`LaminusGcodeProducer` maps it to READY / NOT_READY / UNREACHABLE). |
| `get_catalog() -> Catalog` | |
| `merged_config(machine_ref, process_ref, filament_refs, timeout=None)` | Slice-cache fingerprint uses `timeout=10`. |
| `slice(SliceSpec, output_dir) -> artifact path` | Start → poll (≤ ~620 s) → download. `SliceSpec.prepared` = a ready-to-slice project (`PREPARED_PROJECT`). |
| `catalog_health(timeout)` / `request_catalog_rebuild(timeout)` | Catalog readiness (200 → body, 503 → "building" marker) and "rebuild now"; used by `catalog_service` status/rescan. |
| `compatible_presets(catalog, machine_preset, kind)` | Default: presets naming the machine in `compatible_printers` (needs a catalog, so it stays here; `default_compatible_presets` is the pure rule). Laminus overrides it with OrcaSlicer's rule (`laminus_compatible_presets`): an empty `compatible_printers` is universal — shared `OrcaFilamentLibrary`, user presets and the machine's own vendor bundle — and abstract bases (`instantiation: "false"`) are skipped, mirroring the sidecar's `machine_presets`; a user machine also matches presets naming its direct parent (`inherits`, Orca's parent-printer rule, one level). |
| `resolved_compatible_presets(catalog, machine_preset, kind)` | The provider's own answer when it can give one (may do network I/O: call off the event loop). Default: `compatible_presets`. Laminus asks the sidecar's `machine_presets` and falls back to its local rule. The printer profile lists (`GET /printers/{id}/profiles`) use it. |

Offline **`FormatProvider`** (`providers/format_provider.py`; Laminus: `providers/laminus/format.py`) — local file work, no network, no URL:

| Method | Notes |
|---|---|
| `curated_settings() -> tuple[CuratedSetting(key, label, kind, options), ...]` | Keys job/printer overrides / embedded-settings view may touch, with display labels and a UI hint (`kind` bool/enum/text, accepted `options`) (replaces `curated_override_keys` + core `_SETTING_LABELS`). `curated_keys()` is the key tuple. |
| `parse_estimates(artifact, plate) -> PlateEstimate(grams, seconds, per_extruder_grams)` | Each field `None` independently when unreadable. |
| `parse_plate_objects(artifact, plate) -> PlateObjects \| None` | BIZ-404: the sliced plate's labelled objects (`label`, footprint `polygon` in slicer bed mm or None) and `bed` (`PlateBed` width/depth/origin) for the closeout plate map; geometry only, no object → part link. None when the artifact carries no labels or they repeat. Default None. Laminus: `EXCLUDE_OBJECT_DEFINE … POLYGON=` / `M486` extrusion extents / `.gcode.3mf` `plate_N.json` `bbox_objects`, bed from `printable_area` (labels forced on by Laminus, BIZ-407). |
| `embedded_overrides(project) -> dict` | The settings the project file's author changed from its own preset, with the file's values; re-applied onto the routed printer's preset (job > these > printer). Default `{}`. Laminus: process entry of `different_settings_to_system`. |
| `inspect_overrides(project, merged_config, slots) -> OverrideInspection` | `has_embedded_settings`, `setting_changes: (SettingChange(key, from_value, to_value),)`, `slot_warning: SlotWarning|None`, `has_findings`. |

DTOs live in `providers/contract.py`; routes serialize them to the unchanged JSON (`from`/`to`, `slot_warning`).
Capability flags: `PREPARED_PROJECT`, `TOOL_MAPPING`, `SUGGEST_PROFILES`. Packing loose models is not here: it is the `3mf.construct` capability (`ProjectConstructor`, BIZ-296).

DTOs: `Catalog(machines, processes, filaments, raw)` of `Preset(ref, name, compatible_printers, raw)`;
`catalog.ref_for(kind, name)` / `names(kind)` / `refs(kind)` replace the ad-hoc `{m["name"]: m["uuid"]}`
maps. `Catalog.raw` is the legacy `{"machine": […], "process": […], "filament": […]}` JSON the catalog route
serves unchanged. Errors: `SlicingProviderError` (`SidecarError` maps to it); `SlicingProviderNotReady`.

Accessors (`providers/slicing.py`; the provider is a `gcode.produce` **plugin**, never a registry entry — BIZ-290/BIZ-291):
- `default_provider_id()` → the plugin id serving `gcode.produce` by default: the host's selection row when enabled, else the one enabled provider, else `None`.
  `enabled_provider_ids()` lists the enabled ones; `effective_provider_id(preferred)` is a printer's preference else the default.
- `slicing_provider_for(plugin_id)` / `gcode_producer_for(plugin_id)` → that plugin's `SlicingProvider` / neutral `GcodeProducer`, or `None` when the plugin is
  unknown, disabled, unconfigured (no URL: saved plugin setting > deprecated `LAMINUS_SIDECAR_URL` read by core > the plugin's `defaults.toml`; see `provider_url()`),
  has invalid settings, or lacks the accessor. `get_slicing_provider()` is `slicing_provider_for(default_provider_id())` (catalog, presets and other callers with no printer).
- The queue does not use the default: `slice_resolution.resolve_slicing(printer, filename)` picks the printer's `preferred_slicer_plugin_id` (else the default) through
  `resolve_work`, probes only that provider, and blocks the job with a specific reason when it is down or missing (the old "not configured / not ready / unreachable"
  texts are unchanged). An explicit preference never falls back to another provider.
- `get_format_provider()` → the offline `FormatProvider`, **never `None`**, a separate object from the slicing provider
  (its methods `curated_settings`, `parse_estimates`, `inspect_overrides` are local file work and cannot call a server, so
  gcode in the library still parses with no sidecar configured). Registered per name with `register_format_provider`.

### The sync/async rule

The slicing provider is **sync** and is called from the queue's `ThreadPoolExecutor` (4 threads; a slice
polls up to ~620 s) or via `asyncio.to_thread` / `run_in_executor` from routes. Never call its methods on the
event loop directly — the queue loop's non-blocking behavior depends on it. The inventory provider is **async**
(httpx `AsyncClient`) and is awaited through `host.call` (never from the queue loop itself: the completion path schedules
a fire-and-forget task). Per-call `timeout` overrides exist so existing short timeouts
(health 2 s, fingerprint 10 s, catalog health 5 s) are preserved; defaults (client 630 s, poll 620 s) are
unchanged.

### Catalog service

`services/catalog_service.py` owns the process-wide catalog cache (`get_cached_catalog() -> Catalog`,
`warm()`, `refresh(session)`, `rescan(session)`, `status()`, the 30 s health memo and the pending drift
remap). `routes/laminus.py` is a thin HTTP layer over it; nothing else imports a route module. It raises
`CatalogUnavailable(detail, status)` (503 unconfigured / 502 unreachable / 504 rescan timeout) that routes
map to `HTTPException`.

## Laminus contract (BIZ-248)

The `3mf.construct` / `gcode.produce` contract (neutral DTOs, queue-pull resolution, settings ownership decision) is specified in
[architecture/laminus-contract.md](architecture/laminus-contract.md); code in `providers/contract.py`. `gcode.produce` is wired into the queue claim path
(`resolve_work` via `slice_resolution`, BIZ-291); `3mf.construct` backs project generation (`get_project_constructor()` + `resolve_construct`, BIZ-296);
every slice runs through `GcodeProducer.produce()` via `SlicerService.slice` (BIZ-295, see §8 there). `SlicingProvider.slice(spec, out, *, should_stop=None)`
polls `should_stop` while it waits (the producer's cancel).

## Adding a provider

**Slicing:** a plugin that provides `gcode.produce` (`provides={"gcode.produce": Provide(version=1)}`) whose instance exposes `slicing_provider(url)`
(an adapter implementing `SlicingProvider`, capability flags set, plus any vendor client next to it under `providers/<name>/`) and `gcode_producer(url)`
(a `GcodeProducer`: identity, `status`, `supports_target`, `profiles`, `curated_settings`), and the adapter package in `ADAPTER_PACKAGES` of
`test_provider_boundary.py`. Core code does not change: the plugin shows up in the capability's providers, in each printer's slicer choice and in the
queue's resolution. (The offline `FormatProvider` is still registered by name with `register_format_provider`.)

**Project construction:** a plugin that provides `3mf.construct` (exclusive) whose instance exposes `project_constructor(url)` returning a
`ProjectConstructor` (`identity`, `status`, `construct`, and optionally `list_objects(path) -> [ModelObject]` (BIZ-356) and `plate_manifest(path) -> PlateManifest | None`; `ConstructInput` carries `object_id` / `plate` / `rule` (split | together | solo) for 3MF objects and plate bundles — Laminus sends those to `/pack/mixed`, plain split STLs to `/pack`; per plate, instance counts by `ConstructRequest.inputs` index; the default reports none, BIZ-359); project generation then uses the selected one.

**Filament inventory:** a plugin — `app/plugins/<id>/` exporting `MANIFEST` (`PluginManifest`: id, `provides={"inventory.filament": Provide(...)}`, `settings_model`,
`secret_fields`, `factory`, `capabilities`, `ui`), a provider class implementing the ABC, nothing else (bundled plugins are discovered: any sub-package of `app/plugins/` that exports `MANIFEST`), the
package in `ADAPTER_PACKAGES`, and a parameter in the provider contract suite
(`tests/plugins/test_filament_inventory_contract.py`). Map vendor errors to `InventoryProviderError`. No core file changes.

## Testing

- `backend/tests/fake_providers.py`: `FakeInventoryProvider`, `FakeSlicingProvider` (records `calls`,
  `fail_with` / `fail_on[method]`, canned `estimates` / `merged` / `health_script`). Patch the accessor **in the
  module under test** (inventory: `await use_provider(fake)` from `tests/inventory_helpers.py` makes it the active provider; the plugin host is configured per test by `session_factory`);
  the accessor reads `slicing.configured_server_url()` at call time, so `patch("app.services.providers.slicing.configured_server_url")`
  (or the `laminus` plugin settings) selects the server.
- Adapter tests run against the real wire formats: Spoolman via `spoolman_upstream` (the real
  `tests/spoolman_mock.py` app behind an httpx transport), Laminus via a mock `httpx.Client` transport
  (`sidecar` fixture in `test_slicing_provider_contract.py`).
- `tests/catalog_helpers.py` primes/inspects the catalog cache (`prime_catalog`, `cached_raw`,
  `patch_cached_catalog`).

## Conformance

Every core capability is checked against the same **host-side contract**, once, by `backend/tests/plugins/test_provider_conformance.py`
(helpers: `tests/plugins/conformance.py`). It exercises fake providers registered at runtime (valid, incomplete, failing,
timing out, misdeclaring), so adding a provider never touches a core service and the suite never needs a printer or a network.
What differs between capabilities (what an operation *means*) stays in that capability's own suite: `test_filament_inventory_contract.py`
(inventory, run against fakes, Spoolman and Local), `test_routed_capability.py` (printers), the slicing-provider and notification
suites. Those remain the owners of behaviour; the shared suite only checks what the host promises everyone.

### Which contracts are normative

| Capability | Mode | Required operations (a provider without one is rejected) | Optional: feature flags (each gates specific operations; claim only what works) |
|---|---|---|---|
| `inventory.filament` | exclusive | `get_spool`, `list_materials`, `list_spools`, `test_connection` | `LABEL_SCAN`, `MANAGE_MATERIALS`, `MANAGE_SPOOLS`, `PROFILE_LINKS_READ`, `PROFILE_LINKS_WRITE`, `REMOTE`, `TAG_LINKS`, `TRACKS_WEIGHT`, `WRITE_WEIGHT` |
| `printer.client` | routed | `connect`, `connected`, `connection_problem`, `delete_file`, `delete_recording`, `disconnect`, `download_file`, `get_alarms`, `get_capabilities`, `home`, `home_axes`, `is_idle`, `is_printing`, `jog`, `jog_z`, `list_files`, `list_recordings`, `open_recording`, `open_recording_thumbnail`, `pause_print`, `print_tracking`, `print_usage`, `refresh_topology`, `request_status_update`, `resume_print`, `resume_print_tracking`, `select_tool`, `send_gcode`, `set_bed_temp`, `set_chamber_light`, `set_chamber_temp`, `set_fan_speeds`, `set_nozzle_temp`, `set_slot_filament`, `start_print`, `stop_print`, `upload_file` | none defined |
| `notify.channel` | fan_out | `deliver`, `test_connection` | none defined |
| `gcode.produce` | choose_one | `gcode_producer` | none defined |
| `3mf.construct` | exclusive | `project_constructor` | none defined |
| `library.source` | routed | `describe`, `download`, `list_catalog`, `test_connection` | `BACKLINK`, `BROWSE` |

*Normative* (a provider that breaks any of these fails validation or the suite): the capability **id and contract version** it
declares (`Provide.version` must equal the catalog's); the **required operations** above (the Protocol's members, or the
definition's `required_methods`; the host checks that a Protocol's members exist, and that `required_methods` are `async`); a **closed feature vocabulary** for core capabilities (a flag the
capability does not define is rejected; a plugin-defined capability that lists no features stays open); **neutral outcomes**; and
**secret-safe diagnostics**. The table is generated from `CapabilityDef` (`required_operations`) and a test fails if it drifts.

*Optional* (never required, never checked beyond "claimed means implemented"): feature-gated operations; `Provide.routers`;
`UiContribution`; events (`subscribes`/`defines_events`); `optional` capabilities. Printer vendor plugins serve `printer.client`
through their client class (the plugin's `factory`) instead of a `provides` entry; `test_every_bundled_printer_plugin_satisfies_the_printer_client_contract`
holds that class to the same operation list.

Printer clients declare their required print file with `print_artifact_kind`. The default is `gcode`, and archive-based printers can
declare `gcode_3mf`. The job handler uses this format to choose a compatible `gcode.produce` provider for a model file.

### What the shared suite asserts, per capability

| Behaviour | Outcome | Test |
|---|---|---|
| A valid fake registers, is selected/enabled and exercised with no core edit | serves; the call is `ok` | `test_a_valid_provider_registers_serves_and_is_exercised_without_editing_core` |
| A required operation is missing | the entry is **rejected** (`host.rejections`, `GET /plugins` → `error`), never called (`inactive`) | `test_a_provider_missing_a_required_operation_fails_validation_and_serves_nothing` |
| Advertises a feature the capability does not define | rejected | `test_a_provider_advertising_a_feature_the_capability_does_not_define_is_rejected` |
| Declares another contract version | rejected | `test_a_provider_claiming_another_contract_version_is_rejected` |
| The provider raises | `CallResult(ok=False, reason="error")`; secrets masked, no traceback, `last_error` recorded on the plugin only | `test_a_failing_provider_is_a_neutral_error_that_hides_secrets_…` |
| The provider hangs | `reason="timeout"` naming the limit | `test_a_timing_out_provider_is_a_timeout_outcome_naming_the_limit` |
| One provider fails | unrelated plugins keep serving; a healthy replacement clears the error | `test_a_failing_provider_leaves_unrelated_plugins_serving_…` |
| Disable / uninstall / reinstall | stops all calls at once; re-registering restores them | `test_disabling_or_removing_a_provider_stops_every_call_…` |
| Every bundled provider | matching version, known feature vocabulary, builds and validates | `test_every_bundled_*` |

Host outcomes are always one of `CallResult.reason` = `ok` \| `inactive` (no active provider, or the entry was rejected) \| `timeout` \|
`error`; callers never see a provider exception, and `CallResult.exception` (which may embed a secret) is never persisted: show it only
through `PluginHost.redact`.

### Adding a capability to the shared suite

Add a `Kit` to `KITS` in `tests/plugins/conformance.py`: a factory for a well-behaved provider and the name of one operation to
exercise. Every test above then runs for it. Keep its capability-specific behaviour in its own suite.

### Boundary checks and their exceptions

Core services and shared UI never import provider implementations or branch on a plugin id. The scans below are forgetting-guards for imports and for comparisons with an id (they do not prove the absence of every possible indirect branch). Three scans enforce it on `app/`
(and one on `frontend/src`); an allowlist entry is a *documented compatibility exception* with its reason in the test, and a stale
entry fails the test, so the lists only shrink:

* `tests/test_plugin_id_boundary.py` (all bundled plugins, derived from the plugin directories): no module outside `app/plugins/` imports
  a bundled plugin package or compares a value with a bundled plugin id. **No exceptions.**
* `tests/test_provider_boundary.py` (slicing and inventory adapters): adapter-internal modules, vendor symbols and `httpx` stay behind the
  adapters; exceptions: the accessor modules that register an adapter, the Laminus connection settings handed to its plugin, and the
  `HTTPX_ALLOWED` modules that talk to something other than Laminus/Spoolman (printers, webhooks, notification channels, camera, discovery, the
  GitHub installer).
* `tests/test_vendor_extraction_boundary.py` (printer vendors) and `tests/test_no_provider_in_core.py` (inventory providers): the migrations,
  models, auth scopes and the legacy dual-write key names are the permanent exceptions.
* `frontend/src/inventoryGuard.test.ts` and `frontend/src/pluginIdGuard.test.ts`: UI code does not name a provider or branch on a plugin id.
