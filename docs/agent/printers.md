# Printer Integration & Protocols

The vendor-abstraction is the most-extended part of the codebase. Adding a printer vendor = one **plugin package**
`app/plugins/<vendor>/` (client class in `client.py`, optional `alarms.py`, a `MANIFEST` declaring its manufacturers/models +
`themis-plugin.toml`); everything downstream (fleet, queue, slicing dispatch) is vendor-agnostic and names no vendor.

## The contract: `AbstractPrinterClient` (`services/abstract_printer_client.py`)

**Must implement (abstract):** `connected` (prop), `connect(loop)`, `disconnect(timeout)`,
`check_staleness()`, `start_print(file_name, options)`, `stop_print()`, `pause_print()`,
`resume_print()`, `send_gcode(gcode)`, `request_status_update()`.

**Override as needed (have defaults):** `connection_fields()` (classmethod → add-printer form fields
+ ctor kwargs the factory passes; `ConnectionField.quick_add=True` puts a field on the scan's quick-add row — Bambu:
`serial_number`, `access_code`; `connects=False` marks a per-print option (Bambu `use_ams/bed_leveling/flow_cali/timelapse`,
Elegoo `bed_type/bed_leveling/timelapse`, Moonraker `toolheads`) whose edit never voids setup; `required` fields missing from a saved config keep the printer unconfigured, no client built — BIZ-369), `get_capabilities()` (`PrinterCapabilities` flags drive UI controls),
`is_idle`/`is_printing` (props), `file_upload_supported`, `upload_file(data, filename)`,
`print_artifact_kind` (`gcode` or `gcode_3mf`, the driver’s required print file),
`raw_gcode_supported` / `sliced_archive_supported` (which pre-sliced library files the vendor prints as-is — `.gcode` /
`.gcode.3mf`; Bambu = False / True, others True / False),
`get_loaded_filaments()` (legacy material reports), `camera_rtsp_url`/`camera_mjpeg_url`, `home`/`jog_z`/`set_bed_temp`/`list_files`/`delete_file`/`download_file` (capabilities `file_browser`/`file_delete`/`file_download`; Bambu = FTPS `LIST`/`DELE`/`RETR` over root + `/cache`, Snapmaker = Moonraker `/server/files/directory?extended=true` + `/server/files/gcodes/<path>` with inline metadata, Elegoo = SDCP list + delete only; ids are vendor paths — `PrinterFile.id` — handed back verbatim; verified against virtual printers in CI and real ones via `backend/protocol_verification`)/`jog`/`home_axes`/`set_nozzle_temp`/`set_chamber_temp` (console capabilities `axis_jog`/`home_axes`/`nozzle_temp`/`chamber_temp`/`direct_upload`; Bambu + Snapmaker via G-code, Elegoo only `direct_upload` + bed `temp_control` until its SDCP axis/setpoint commands are verified on hardware)/
`set_fan_speeds`/`set_chamber_light`, `printer_type` (ClassVar, the legacy key rows/backups/discovery still carry),
`serialize_state(printer_id)` (the vendor's normalized status dict — see below; base default = identity only),
`camera_configured` (default: a camera URL is stored; override when the feed isn't URL-based) / `camera_stream()` / `camera_snapshot()` / `camera_unavailable_reason()` (the client produces its own camera feed for the core camera hub; defaults proxy `camera_mjpeg_url`; Bambu transcodes RTSP, or reads P1/A1 JPEGs, in `plugins/bambu/camera.py`), `start_video_stream()`/`ping_video_stream()`/`stop_video_stream()` + ClassVar `video_stream_keepalive` (camera activation around a stream: start may return the stream URL or raise `CameraUnavailable` → 503; ping runs only when keepalive is True; stop fires when the viewer leaves; defaults no-op — Elegoo Cmd 386), `CommandRejected` (raise from a control method with a user-facing reason → global 502 handler / queue start-failure reason; `False` still means rejected for an unknown reason),
`list_recordings`/`open_recording(id, byte_range)`/`open_recording_thumbnail(id)`/`delete_recording(id)` (capabilities `recordings`/`recording_delete`; see **Recordings** below), `print_object_states(labels)`/`skip_objects(labels)` (BIZ-396, capability `skip_objects`; default raises `SkipObjectsUnsupported`; Moonraker = Klipper `exclude_object` status + `EXCLUDE_OBJECT NAME=`, labels matched case-insensitively; mock implements it; Bambu/Elegoo not yet), `set_slot_filament(position_id, SlotFilament)` (BIZ-453, capability `slot_filament_write`; raises `SlotFilamentError` unless the printer confirmed it; Bambu only, `plugins/bambu/slot_filament.py`), `dispatch_exclusion()` (BIZ-411; default None — a plugin may return a reason its printer takes no queue work, shown by the dispatch explainer and honoured by the claim loop), `slice_tool_mapping` (ClassVar bool, default False; True = the 3MF's filament→tool routing is baked in at slice time — Snapmaker),
`SSDP_PORTS` (optional ClassVar tuple; discovery listens for announcements on these — Bambu). The camera routes only serve a client whose `camera_configured` is true (404 otherwise; default = a camera URL is stored); the feed itself comes from the client.

**Callbacks** (set by `printer_manager.connect_printer`, fired from the client's bg thread via
`run_coroutine_threadsafe(self._loop)`): `_on_state_change(state)`, `_on_print_complete(state)`,
`_on_filament_change(trays)` (only wired if the client has the attr). They no longer call the manager directly: each publishes a typed
event on the process bus (`services/events.event_bus` → `PrinterStateChanged` / `PrintCompleted` / `FilamentsChanged` / `AlarmsReported` (the manager publishes the client's `get_alarms()` on each state change; its handler `on_alarms` feeds the alarm tracker) in
`services/printer_events.py`), and `PrinterManager.subscribe_events()` (called once in the `main.py` lifespan, idempotent) routes them
to `on_state_change` / `on_print_complete` / `on_filament_change`. Handlers are isolated tasks; publishers never wait. Each is bounded by the bus's `handler_timeout` (10 s) except the print-completion handler, subscribed with `timeout=None` because completing a job (commit, inventory deduction, webhooks) must never be cut short.

**`StartPrintOptions`**: `plate_id`, `gcode_path`, neutral `slot_plan` and position-aligned `loaded_filaments`.
The queue forwards the selected positions; only the printer plugin translates them into wire routing.
Per-printer options (leveling/timelapse/etc.) are read from the client's own plugin configuration.

## Plugins & resolution (`services/printer_client_factory.py`, `services/printer_identity.py`)

A printer plugin's `MANIFEST.factory` **is the client class** (never instantiated by the host — a client is built per printer row) and
its `manufacturers` declare the models it supports (`Manufacturer(id, name, models=(PrinterModel(id, name, bed_mm, toolheads),))`;
ids unique per plugin). Bundled: `app/plugins/{bambu,elegoo_centauri,snapmaker,moonraker,mock}/`. `default_enabled=True` for all but `mock` (so
existing printers are not dormant after upgrade; `moonraker` too); `mock` is enabled only when core reads `THEMIS_MOCK_PRINTERS` (tests/dev; deprecated, see docs/plugins.md).

`printers` rows carry `plugin_id` + `manufacturer_id` + `model_id` (+ `model_uuid`, the core registry's stable id — `services/printer_model_registry.py`, `GET/PATCH /printer-models`; see data-model.md) (v042 backfilled from the legacy `printer_type`:
`bambu`→bambu/bambu/p1s, `elegoo_centauri`→elegoo_centauri/elegoo/centauri, `snapmaker_extended`→snapmaker/snapmaker/u1_extended,
`mock`→mock/mock/mock; the Bambu plugin offers every Bambu model). `printer_identity.LEGACY_IDENTITY` is that mapping. A printer created from an identity triple stores its client's own `printer_type` (e.g. `snapmaker_extended` for plugin `snapmaker`) so badges and old consumers keyed on it keep working; creating one on a **disabled** plugin is a 422. Fleet backup carries the triple; import keeps a backup's triple verbatim (an uninstalled plugin ⇒ imported dormant) and maps an old backup's `printer_type` through `LEGACY_IDENTITY`.

- `client_class(key)` — client class for a plugin id **or** a legacy `printer_type`; None if no such printer plugin.
  `create_client(printer)` uses `printer.plugin_id or printer.printer_type`; `create_client_from_config(plugin_or_type, cfg)`; both pass only
  `connection_fields()` names to the ctor (+ callbacks if the ctor accepts them); unknown → `ValueError`.
- `printer_client_plugins(enabled_only=)`, `enabled_client_classes()` (what discovery sweeps), `printer_type_names()`, `printer_type_plugins()`.
- `printer_identity`: `declared_model(plugin_id, mfr, model)` (raises `IdentityError`), `resolve_legacy(printer_type)`,
  `dormant_reason(plugin_id)` (`plugin_removed` | `plugin_disabled` | None), `printer_model_catalog()` (what `GET /printers/types` returns).
- **Dormancy:** a printer whose plugin is disabled/removed keeps its row + identity but `printer_manager.is_printer_ready` is False and
  `/fleet` flags `dormant`/`dormant_reason`. `printer_manager.set_printer_plugin(id, plugin_id)` records the mapping (create, import, startup).

## Moonraker protocol family (BIZ-148)

`app/plugins/_protocols/moonraker/` is the shared transport: `client.MoonrakerClientBase` (WebSocket JSON-RPC subscribe + reconnect, HTTP control via
`httpx`, file browser/upload/download/delete, completion + klippy-state reconciliation, camera discovery via `server.webcams.list`,
normalised `klipper_alarms`), `files.py` (gcodes-root helpers), `alarms.py`. A plugin subclasses it for what is its own:
`app/plugins/snapmaker/client.py` (four tools, `print_task_config` trays, camera fallback URL, tool-mapping, no fan control) and
`app/plugins/moonraker/` — the **generic Klipper provider**: it is manufacturer-neutral; branded integrations each own a separate plugin. `printer_type` key `moonraker`.

* **Models:** only `moonraker/generic/custom_klipper` (`PrinterModel(custom=True)`). Bambu, Elegoo Centauri Carbon and Snapmaker U1 use their own plugins. Voron/Sovol are no longer advertised by this plugin; historical registry records and bindings are retained without rebinding.
* **Ownership (BIZ-391):** one immutable plugin binding per physical printer. Create/edit return 409 for a host or serial already owned by another row, even if disabled/dormant or using another port/model/plugin. Import skips conflicts with warnings. Host comparisons ignore case, surrounding spaces and a trailing DNS dot; serial comparisons ignore case/spaces. Different DNS aliases or IPs require a shared serial to detect the same device. Multiple printers behind one hostname are outside this initial fleet. Delete a binding before assigning the device to another plugin. v081 database triggers guard concurrent writes; old duplicates remain stored, but startup/manual connection testing blocks them until reconciled.
* **Multi-toolhead (BIZ-277):** `toolheads` in `connection_config` is only the pre-connect guess of which `extruderN` objects to subscribe to
  (1..8; out of range logs a warning, never silently); a topology refresh reads the real extruders from Klipper's `configfile`, unclamped.
  The registry's per-model `toolheads` only pre-fills the field. **Slots:** with a Happy Hare MMU (`mmu` object, subscribed always —
  Klipper skips it when absent) the printer *reports* one slot per tool (`T<n>`, filled from gate `ttg_map[n]`: `gate_status` 0 = empty,
  `gate_material` split by `split_type`, `gate_vendor` (Generic/NONE = unknown), `gate_color` hex → `#RRGGBB`, a name kept as text);
  `_protocols/moonraker/mmu.py` parses it, a change to those fields only (not `action`/`filament_pos`) fires the filament callback and a
  topology refresh. Without an MMU the user declares positions (topology refresh `positions`). Either way >1 slot needs
  `gcode_macro T0..Tn` (Happy Hare generates them), and `SlotTools` maps the matched slot to the slicer tool (`slice_tool_mapping`).
  Change detection compares the *derived* slots (Happy Hare flips `gate_status` 1↔2 on every toolchange; that is no change). Known
  limits: a spool binding follows the tool id `T<n>`, not the gate, so an endless-spool `ttg_map` remap keeps it on the tool; a gate with
  unknown status (`-1`) but a material counts as loaded; if the MMU disappears, the last reported slots come back as declared positions.
  Other MMU stacks (AFC, klipper-toolchanger) are follow-ups.
* **Backups:** a printer exports/imports with its identity triple, so a Moonraker printer re-imports bound to `moonraker`. An old backup entry
  with only a legacy `printer_type` is mapped through `LEGACY_IDENTITY`; one with **no mapping is skipped, never adopted** by a plugin that
  happens to share the key (`printer_type: moonraker` in a pre-plugin backup is not a Moonraker-plugin printer).
* **Verification status:** generic Klipper is validated against the virtual Moonraker; the only real-hardware check is
  `protocol_verification/test_moonraker_mmu.py` (Happy Hare `mmu` field shapes, skipped without an MMU); do not read "declared" as "hardware verified".
* **Custom model:** the add flow asks for bed X/Y (stored on the printer row, `PrinterCreate.bed_x_mm/bed_y_mm`) and the form has a
  `toolheads` field (stored in `connection_config`, default = the declared model's count via `connection_fields_for(model)`). Both are
  user-owned and survive edits/upgrades.
* **Optional hardware** (fan, extra extruders, chamber, webcam, filament sensors) is tolerated when absent: Moonraker omits unknown objects,
  telemetry reads only what is present, and `get_capabilities()` reports `fan_control`/`camera`/`multi_nozzle` from what was actually seen
  (`set_fan_speeds` refuses when there is no `fan` object). A topology refresh discovers configured extruders/nozzle sizes and updates subscriptions on the existing WebSocket.
* **Discovery:** a Moonraker host answers every Moonraker-protocol plugin's probe, so `/printers/discover` lists it once **per plugin**
  (`snapmaker_extended` and `moonraker`); the user selects one plugin binding for the physical printer. A printer is never rebound to another provider: `plugin_id`
  is immutable, `PATCH` can only move to another model the *same* plugin declares, and the same hardware offered by two plugins is two
  registry identities (`tests/api/test_moonraker_plugin_api.py`).
* **Transport (BIZ-435/437, shared by every Moonraker plugin):** `connect` is idempotent and starts a WS thread plus a `-wd` watchdog
  (`check_staleness`: no frame for `STALE_TIMEOUT` = 2.5 × `PING_INTERVAL` closes the socket); reconnects back off with
  `_protocols/backoff.reconnect_delay` (1 s → 60 s, ±25 % jitter, shared with Elegoo; resets after a session that received frames);
  `disconnect` joins both threads. `notify_klippy_ready` re-subscribes. A Klipper shutdown/disconnect or a WS drop **during a print** latches
  `print_state=error` + message (`failure_latched`) until a new print starts — no new event: core's polling reconcile sees an idle FAILED
  printer and fails the job. Duplicate state publications are deduped on the serialized view. `connection_problem()` names a rejected API key
  (401/403 handshake) or a not-ready Klipper; `printer_setup.failure_hint` shows it. Identity from `printer.info`/`machine.system_info`
  (`hostname`, `firmware`, `serial`, `model`, shown on the normalized state).
* **Telemetry/console (BIZ-438/439):** `gcode_move.speed_factor`, `toolhead.homed_axes`, one chamber `temperature_sensor`/`heater_generic`
  (`temperatures.chamber`), `filament_switch_sensor`/`filament_motion_sensor` objects found via `printer.objects.list` →
  a `FILAMENT_RUNOUT` warning while printing. Multi-extruder: `set_nozzle_temp(c, tool)` = `SET_HEATER_TEMPERATURE` per heater;
  `select_tool(n)` sends `T<n>` (capability `tool_select`: >1 extruder **and** a `gcode_macro t<n>` for one of them; the U1 has native T0..T3, no macros; `POST /printers/{id}/tool`,
  refused while printing). `jog` sends `G91/G1/G90` as one script; `jog_z(force)` on an unhomed Z sets `SET_KINEMATIC_POSITION Z=0` first.
  Camera: webcam `snapshot_url` from `server.webcams.list` (absolute or relative), key header only to the printer's own host; job cover =
  largest thumbnail from `/server/files/metadata` (`cover_url`; skipped when an API key is set — the browser can't send it). Alarm
  `help_url`s point at the Klipper status reference.
* **Measured usage (BIZ-436):** `print_usage()` = `print_stats.filament_used` (mm) + `total_duration` (s), only for the file this client
  started and only once Klipper has reported it printing (so a stale reading from the previous print is None; a print running across a Themis restart is resumed from the job's `print_tracking` detail). Core reads it as a print ends
  (`completion_events.measured_usage`, connected client only, 0 < mm < 1e9) into `measured_usage` on `job.complete` (queue source) and
  `job.attempt_ended` (failed/cancelled); inventory uses it only when the plugin sent no UsageReport for that attempt, splitting length across
  slots by the slice estimate and converting with the spool's density/diameter (no density: a completed print keeps the estimate, a failed one
  records `source=none` with a note).
* **Jobs:** raw `.gcode` only (`raw_gcode_supported`, no sliced archive); G-code machine eligibility (BIZ-263) and the normal queue/slicing
  resolution apply before dispatch. Completion = `print_stats.state` → `complete` (fires once); `cancelled`/`error` → FAILED.
* **Setup:** Moonraker listens on 7125; if `[authorization]` requires an API key, paste it in the form (stored as the password field
  `api_key`, never returned by the API). Printers on a different VLAN need the range passed to discovery.

## Status payload decode (E2)

Every vendor plugin parses its MQTT/WebSocket status payload into pydantic models (`plugins/<vendor>/status.py`; Moonraker family in
`plugins/_protocols/moonraker/status.py`) **before** anything reaches the client's state or `AbstractPrinterClient` consumers. The
shared, vendor-neutral helper is `plugins/_protocols/payload.py` (`PayloadModel`, `decode_payload`, `PayloadWarnings`).
- **Keep the good fields.** A field that fails validation is dropped, so the model and the cleaned dict (`state.raw` / `raw_data` hold
  the cleaned payload) read exactly as if the printer had not sent it, and whatever the client does for an absent field happens.
  Siblings still apply; one bad field never drops the message or blanks the state. A payload that is not a JSON object is dropped whole.
- **Warn, throttled.** Each drop logs a warning naming the printer, the dotted field path and a short repr of the value. Per
  `(printer, field)` the first occurrence logs, later ones inside `WARN_INTERVAL_S` (600 s, a constant in `payload.py`; no env var) are only
  counted, and the next one after the interval logs with "N similar suppressed". One `PayloadWarnings` per client; tests inject
  `clock` (no sleeps).
- **Identifiers are not defaulted.** A Bambu AMS tray whose `id` is malformed is dropped whole (a *missing* id still reads as 0; a malformed unit `id` still reads as 0), so it can never be filed under another slot.
- **Same coercions as before.** `PyFloat` / `PyInt` call `float()` / `int()` (so numeric strings still work and give the same value);
  `Number` keeps an int an int; `Scalar` keeps any JSON scalar as sent. Use `present(model, name)` for "sent" vs "absent".
- **Scope.** Status/attribute streams only. Command-ack/response parsing (Elegoo `sdcp/response`) and HTTP bodies (Moonraker
  `printer/objects/query` used for topology, file listings) are not decoded this way.
- **Adding a vendor:** model the fields the client reads, decode at the top of the message handler, read from the model.

## Status serialization (`AbstractPrinterClient.serialize_state`)

Each client returns its normalized dict (module-level `serialize_bambu` / `serialize_elegoo` / `serialize_snapmaker` in the plugin's
`client.py`, called by the method; the base default is `{id, printer_type, connected}`); `printer_manager.get_normalized_state` calls it and
overlays `status_reason` (the worst current alarm of a paused printer, warning and up, or of a failed one, error and up; `services/alarms.status_reason`; null when there is none), `connected`, `capabilities`, `awaiting_plate_clear` and `idle` (connected and the client's own `is_idle`; `plate-cleared` refuses a connected printer that is not idle, and the UI gates its plate-clear prompts on `idle`). Consumed by `fleet.py` and the WS `printer_state` broadcast.
Normalized keys: `state, current_print, progress, remaining_time, layer_num, total_layers,
temperatures, fan_model/aux/box, speed_factor, klippy_state, cover_url`. `loaded_filaments`/`awaiting_plate_clear`/`queue_on`/`enabled`
come from the DB row in `fleet.py`, not the serializer.

## Slicer machine profile per model (BIZ-294)

A printer has no machine profile of its own. `services/slicer_profiles.py` resolves it: `Printer.machine_profile_override` (advanced raw override) → else the
`printer_model_slicer_profiles` row of the printer's model for the provider that slices it (preferred slicer, else the default) and its `nozzle_variant`
(NULL = the model's default row). `PrinterView.machine_profile` / `profile_reason` carry the result into `slice_resolution.resolve_slicing`: an enabled provider
with no profile for the model/variant is **ineligible** (`preference_ineligible` / `default_ineligible`, a hard, non-recoverable block whose message is
`no machine profile for <model> <variant> — slicing paused`) — checked before readiness, never a silent fallback to another provider. The queue engine slices
with the resolved name (`_slice_params`, estimates, cached-version checks, manual slices), and `TargetPrinter.machine_profile` hands it to the neutral
`GcodeProducer` contract. Model targets ("any printer of this model") match on `printers.model_uuid`; nozzle differences never split a model. UI: Settings →
Printer models sets the profile once (provider suggestions via `SlicingProvider.suggest_machines` / `nozzle_variants`, an optional capability — Laminus implements
it against its profiles API; manual pick always works), the add-printer wizard asks only when the model has none, and Edit printer has a *Nozzle* dropdown
listing just the variants the model maps.

## Slicing pipeline (`SlicerService` → Laminus sidecar)

**Engine version pin (BIZ-416):** a printer's `pinned_slicer_version` rides `SliceRequest.slicer_version` → `ProduceRequest.pin_engine_version` → `SliceSpec.engine_version`; Laminus gets it as the `slicer_version` form field of `/api/v1/jobs` and `/slice/prepared` (422 if that release isn't installed under its `ORCA_VERSIONS_DIR`). `SlicingProvider.ENGINE_VERSIONS` / `engine_versions()` lists releases (Laminus `GET /api/v1/slicer/versions`; an older sidecar's 404 falls back to its one health version).

**As of the 2026-06-23 Orca-sidecar migration, Themis does not invoke OrcaSlicer locally for
production slicing.** `SlicerService.slice(SliceRequest)` hands the slice to the resolved `gcode.produce` plugin's
neutral `produce()` (BIZ-295); `LaminusGcodeProducer` resolves `machine_preset`/`process_preset`/`filament_presets` names to
UUIDs against the cached profile catalog and delegates the whole slice — 3MF assembly, profile resolution, gcode
generation — to a separate Laminus process over HTTP (`SlicingProvider.slice` → Laminus adapter: `slice_start` →
`poll_status` (checks the cancel token between polls) → `download`). The
pre-sidecar local pipeline (preset resolver, profile index, config/3MF builders) was deleted in BIZ-261.

**Slice-side tool mapping** (`SliceRequest.tool_index` / `filament_map`, set by `slicer_service.slice_side_mapping(client,
tool_index, filament_map)` in `queue_engine._slice_request` and the jobs route; BIZ-295 replaced the old `prepare_hook`) is
applied by the producer to a **job-scoped copy** of the source 3MF in the job's output directory, not the original. `source_3mf` is the shared library file every job/printer referencing that upload resolves
to; running the hook on it directly would mutate it for every other consumer (this was a real
regression, fixed — see the git log around `slicer_service.py`). Recovery tier: on `SliceError`, the
sidecar itself retries geometry-only; the remap isn't Themis's to re-run on that retry.
`filament_profile` (from the matched loaded slot) is passed as the filament preset; `filament_colours`
from the job ask.

**Tool routing is vendor-agnostic:** `tool_index`/`filament_map` were never 3MF-builder params (the builder is gone) — all
routing is delegated to the slicing provider's `apply_tool_mapping`, which still
holds under the sidecar architecture (it's applied to the job-scoped copy described above, same as
before).

**Filament→tool routing is a slicing-provider operation** (`SlicingProvider.apply_tool_mapping(source_3mf, *, tool_index, filament_map)`,
flag `TOOL_MAPPING`; base default raises `SlicingProviderError`; both args empty = no-op; both set = error):
- **Which printers:** only a client with `slice_tool_mapping = True` (Snapmaker) gets a slice-side mapping — `slice_side_mapping` returns (None, None) otherwise
  (Bambu realizes the mapping at print time via `ams_mapping`; Elegoo has none), so their 3MFs are never rewritten.
- **Laminus adapter** (`providers/laminus/adapter.py`): `TOOL_MAPPING = True`; delegates to `plugins/_protocols/three_mf/remap.remap_3mf(prepared,
  *, tool_index, filament_map)` (the code stays in Themis for now; it moves to Laminus's multi-material capability, BIZ-248). It rewrites the prepared 3MF in-place:
  - *Single-extruder* (`tool_index` set): per-object `extruder` metadata in
    `Metadata/model_settings.config` (`<metadata key="extruder" value="{tool_index+1}"/>`,
    1-based), all objects assigned to that tool.
  - *Multi-material* (`filament_map` non-empty list of `{model_filament(1-based), tool_index(0-based)}`):
    1. **`paint_color` rewrite** (nibble-packed TriangleSelector codec in
       `plugins/_protocols/three_mf/paint_remap.remap_paint_color(hex, mapping)`) — swaps every filament
       leaf state (`state=filament+2` → `state=tool_index+3`); byte-exact round-trip.
       Codec: nibbles right-to-left; bits LSB-first per nibble; 2-bit `split_sides`; leaf
       `code==3` → 4-bit nibble for states ≥ 3. *AGPL-sensitive — isolated here to avoid
       licensing contamination of the generic slicer path.*
    2. **Object `extruder` metadata** patch in `model_settings.config` per the map.
    - Plate `filament_maps` in `project_settings.config` is **left untouched** — OrcaSlicer
      ignores it for CLI slicing (spike-proven); `paint_color` + `extruder` metadata is authoritative.
  - `tool_index` and `filament_map` are mutually exclusive.
- The Snapmaker plugin must not import `plugins/_protocols/three_mf/` (`tests/test_tool_mapping_boundary.py`).

**Filament slot resolution** (unchanged): `_slot_for_config(config, loaded)` uses
`loaded[tool_index]` when `tool_index` is set; else `_matching_loaded_filament` (type+color ask).
`_filament_mismatch` gates eligibility. Multi-material: `_mapped_tools_loaded(fmap, loaded)` checks
every mapped `tool_index` has a loaded filament; queue passes N `filament_presets` (one per extruder,
ordered by tool) into `SliceRequest` when `filament_map` is set.

## Filament gating & AMS

Queue claim matches the job's **ask** tuple (`config.ask_*`: manufacturer, type, subtype, color — `filament_matching.evaluate`) against
the printer's `loaded_filaments`: every defined part must be satisfied by the slot's own tuple (names case-insensitive, color `#`/case
ignored, subtype `any` = wildcard, an unknown slot manufacturer fails a manufacturer ask); lowest matching slot wins; conflicting slots
and empty-tool placeholders never match; several model colours may share a slot. The matched slot supplies `filament_profile` (the
operator's per-slot slicer preset). The slot plan and loaded positions reach the plugin without a hardware mapping. A mismatch leaves the job
**queued** (the engine skips it for that printer); the job detail's `filament_match.reasons` list what each slot lacks.

**Legacy filament-report merge** (`printer_manager.on_filament_change`): when the Bambu client fires `_on_filament_change`
with fresh tray dicts, `on_filament_change` merges rather than overwrites — the incoming trays are joined to
the existing `loaded_filaments` by `slot`; each matched slot's `filament_profile` and `spoolman_spool_id`
are preserved from the previous DB value; the slot's tuple (manufacturer/type/subtype/color) is **replaced** from the report and flagged
`reported`. This legacy merge applies only before a topology snapshot exists. Live topology refresh preserves configured empty positions and merges user metadata by stable position identity. Tuple per vendor: Bambu = `tray_type` +
`tray_sub_brands` (variant), manufacturer decoded by the plugin's own `rfid.py` (a non-zero `tray_uuid`/`tag_uid` tag + the material code `tray_info_idx`
looked up in its `TAG_VENDORS` table — one row per RFID spool maker; no tag or an unknown maker = unknown manufacturer; **table
contents are an assumption to confirm against hardware** with `protocol_verification/test_bambu_ams.py`); Snapmaker U1 = `print_task_config` `filament_vendor` ("Generic"/"NONE" = unknown) + `filament_sub_type`
(blank = standard); Elegoo reports none (hand-entered). `filament_id` in a tray dict carries the Bambu AMS material code (e.g. `"GFL99"`)
and is never repurposed for Spoolman.

## Recordings (timelapses)

Printer-held timelapse videos, browsed and streamed through core without core knowing where they live.
Contract (`services/abstract_printer_client.py`): `list_recordings() -> list[PrinterRecording]` (`id` opaque, handed back verbatim;
`name`, `size`, `created_at`, `status` ready|processing|failed, `has_thumbnail`, `print_name`, `print_seconds`), `open_recording(id, byte_range)`
and `open_recording_thumbnail(id)` -> `RecordingStream | None` (sync chunk iterator + `close()`, `status` 200/206, `content_range`,
`accept_ranges`; None = not found; `close()` may be called twice and must be idempotent), `delete_recording(id)`. Raise `RecordingUnavailable` (feature off on the printer -> 409 / a note in the
merged view) or `RangeNotSatisfiable(size)` (-> 416). Core (`api/routes/printer_recordings.py`) passes the single `Range` header through,
streams via `iterate_in_threadpool` and always closes upstream (a stream that opens after the 30 s timeout is closed too). Printer bytes are served from Themis's origin, so only `video/*` plays inline (anything else is an `application/octet-stream` attachment), thumbnails must be raster (jpeg/png/webp/gif, never SVG), and both carry a sandboxing CSP. Shared HTTP plumbing: `plugins/_protocols/http_media.py`
(`pin_to_host` rebuilds any printer-reported URL onto the printer's own host so a reply can't point Themis elsewhere; `open_http_media`, no redirects).

| Vendor | Source | Delete |
|---|---|---|
| Moonraker / Snapmaker | moonraker-timelapse `timelapse` root: `/server/files/list?root=timelapse` (400/404 -> unavailable), `/server/files/timelapse/<path>`; same-stem `.jpg` = thumbnail; `moonraker/recordings.py` rejects traversal | yes (+ preview) |
| Elegoo Centauri | SDCP V3 Cmd 320 (history ids) + 321 (`HistoryDetailList`, batches of 20): `TimeLapseVideoStatus` 1 ready / 3 generating / 4 failed (0, 2 hidden), `TimeLapseVideoUrl`, `Thumbnail`; id = `TaskId`; open re-queries 321 | no (Cmd 322 wipes the whole history) |
| Bambu | TODO: FTPS `/timelapse/*.mp4` + `/timelapse/thumbnail/`; flag off until verified on hardware | — |
| Mock | bundled demo clips in `plugins/mock/recordings/` | yes (in memory) |

Virtual printers: `tests/virtual_printers/fake_moonraker.py` (timelapse root), `fake_sdcp.py` (history + HTTP files, `http_range.py` semantics); hardware checks
`protocol_verification/test_{moonraker,elegoo}_recordings.py`.

## Vendor specifics

### Elegoo Centauri (`plugins/elegoo_centauri/client.py`) — SDCP
WebSocket `ws://<ip>:3030/websocket`; numeric `Cmd` IDs. Upload = **chunked** multipart POST `http://<ip>:3030/uploadFile/upload`
(1 MiB chunks, shared `Uuid`, `Offset`, whole-file `S-File-MD5`; a failed upload deletes its partial file). `PrinterFile.id` is
**relative to `/local/`**; `start_print` (Cmd 128) sends `/local/<id>` + `{StartLayer:0, Calibration_switch, PrintPlatformType,
Tlp_Switch}` from per-printer config `bed_type, bed_leveling, timelapse` (a bare filename is acked but won't start; `StartPrintOptions`
unused). **Ack quirk**: `Data.Data.Ack`, `RequestID` may end in `\x01`. Every control command goes through `_command`: a non-zero ack,
an `sdcp/error` frame or a 10 s timeout raises `CommandRejected` (core: 502 with the reason / queue start-failure reason). State:
`derive_print_state` — known `PrintInfo.Status` wins, unknown-while-printing stays printing, **cancel is latched** over the following
standby (that latched FAILED is how a cancel reaches core's reconcile). Health: exponential reconnect (1→60 s, ±25 % jitter),
`check_staleness` drops a link silent for `STALE_TIMEOUT` (125 s). `stop` during bed calibration is acked and deferred by the firmware.
Behaviour tests run against `tests/virtual_printers/fake_sdcp.py` (`VirtualSdcp`, also a real-socket mode). Full notes:
`docs/elegoo-centauri-client.md`.

### Bambu (`plugins/bambu/client.py`) — MQTT + FTPS
MQTT TLS `:8883` (user `bblp`, pw = access code, `tls_insecure`), topics `device/<serial>/request|report`.
Upload = **implicit FTPS** `:990` (`_ImplicitFTP_TLS`, `prot_p()`, self-signed) — NOT plain FTP.
`start_print` = `project_file` command referencing the uploaded `.gcode.3mf` (param
`Metadata/plate_N.gcode`). **AMS**: `_parse_ams` flattens `print.ams.ams[].tray[]` + external `vt_tray`
into loaded-filament dicts (global tray id = unit*4+tray, external=254; color = 8-hex RGBA→`#RRGGBB`;
skip empty). `on_filament_change` auto-syncs trays → DB `loaded_filaments`. `start_print` sends `ams_mapping`
(from the matched tray) + per-printer flags `use_ams/bed_leveling/flow_cali/timelapse`. Per-printer
config = those flags. Status: `gcode_state` (IDLE/RUNNING/PAUSE/FINISH/FAILED), `stg_cur`, fans (0–15
gears → %). The printer rests in FINISH after a print: FINISH in a new client's first status is an old print, so no completion fires. Camera (`plugins/bambu/camera.py`), chosen by the serial number's model code: X1/P2/H2
= RTSP `:322` via ffmpeg; P1P/P1S/A1/A1 mini = JPEGs over TLS `:6000` (80-byte login, 16-byte frame headers, no ffmpeg; the first,
buffered picture can be hours old and is dropped).
Link: commands are QoS 1 but the printer may never PUBACK, so `_publish` forgets each one once sent (no replay after a reconnect);
`disconnect()` is bounded (`_JOIN_TIMEOUT`). Tests: `tests/virtual_printers/fake_bambu_mqtt.py` (`VirtualBambuBroker`, a real socket).
**Validation status**: built + unit-tested; live hardware validation (FTPS reachability, real AMS field
names, test print with mapping) pending.

### Snapmaker U1 Extended (`plugins/snapmaker/client.py`) — Moonraker/Klipper
Custom Klipper firmware ("SnapmakerU1-Extended"). **Status** streams over the Moonraker WebSocket
`ws://<ip>:<port>/websocket` (JSON-RPC; default port **7125**): `_on_ws_open` sends `server.info` +
`printer.objects.subscribe` + `printer.objects.query` for `print_stats, display_status, heater_bed,
extruder, extruder1, extruder2, extruder3, toolhead`; `notify_status_update` deltas → `_apply_status`
(per-field merge, since Moonraker sends partial diffs); `notify_klippy_ready/disconnected/shutdown` set
`klippy_ready`. `connected` = WS open **AND** `klippy_ready`. **Control** is Moonraker **HTTP** via
`httpx`: `upload_file` = multipart **POST** `/server/files/upload` (`root=gcodes`); `start_print` →
`POST /printer/print/start?filename=`; pause/resume/cancel → `/printer/print/{pause,resume,cancel}`;
`send_gcode` → `POST /printer/gcode/script?script=` (enables `home`/`jog_z`/`set_bed_temp`=`M140`).
Optional `api_key` → `X-Api-Key` header on the WS handshake + every httpx call (blank for an open LAN
printer). `connection_fields` = `ip_address, port (7125), api_key` + per-print options `bed_leveling, flow_cali` (both on
by default; `apply_options` hands an edit to the live client). **Per-print options**: before `print/start` it sends
`SET_PRINT_USED_EXTRUDERS` (tools with grams in the file's `; filament used [g]` footer) and `SET_PRINT_PREFERENCES
BED_LEVEL= FLOW_CALIBRATE=`, as Orca's send window does on U1 firmware below 1.3.0 (the firmware clears them when a print
ends; a refusal is logged and the print still starts). Flow calibration is only switched on when the tools are known: with it on,
the firmware ignores the file's `SET_PRESSURE_ADVANCE`. The U1 profile's start G-code switches leveling on itself, so with
leveling off `upload_file` drops that line. Firmware behaviour is from Snapmaker's `u1-klipper` source; that a print honours
it needs a real-print check. **Faults** (`alarms.py`): standing ones are the `exception_manager` object; a one-shot
one (a filament tangle) arrives only as `notify_exception_notification` while printing (levels 2 pause, 3 stop), becomes a
`U1_<id>_<index>_<code>` alarm, and lasts until the print resumes (a stop-level one also through `error`/`cancelled`). It is
held in memory: a Themis restart during the pause loses the reason. Reconnect: bg-thread `run_forever`
loop + `check_staleness` closes the WS to force reconnect on silence. RPC ids via `itertools.count`
(atomic — `request_status_update` is called from the asyncio thread). **Slicing**: default
`print_artifact_kind = "gcode"`. **State** map (`_NORM_STATE`):
`standby→IDLE, printing→RUNNING, paused→PAUSE, complete→FINISH, cancelled→FAILED, error→FAILED` (app
vocab is IDLE/RUNNING/PAUSE/FINISH/FAILED only). **Filaments**: 4 **manual** slots (slot 0-3 ↔
extruder0-3); `get_loaded_filaments` is unused — slots are user-set in the DB `loaded_filaments`, no
`_on_filament_change` auto-sync. **Camera**: snapshot `http://<ip>/webcam/snapshot.jpg`; `camera_mjpeg_url` =
the webcam Moonraker advertises, else `/webcam/stream.mjpg`. Fan control off (`set_fan_speeds` → False) until the U1 fan is verified (BIZ-434).
Discovery (BIZ-437) offers a host to this plugin only when it is open (no API key) and fingerprints as a U1 (`machine.system_info`
`product_info`, else `print_task_config` in `printer.objects.list`); every Moonraker host is also offered to the generic plugin. Per-tool temps in `state.temperatures["extruders"]`.
**Hardware contract**: `backend/protocol_verification/test_u1_contract.py` (assumptions U-01…U-50, independent probe `moonraker_probe.py`) runs on your network with `python protocol_verification/run_u1.py <ip> [--api-key K] [--write --motion --print --slow]`; CI runs it against `fake_moonraker.py` (G-code effects, autoplay) so the two cannot drift. BIZ-434's open questions (fan objects, T2-vs-T3, tool-change time) land in its findings file.
**Single-filament tool pick** (Project 2 — delivered): user selects a tool (T0–T3) per printer in
`NewJobScreen`; persisted as `job_printer_configs.tool_index`; queue routes via `_slot_for_config` and
applies the routing via the slicing provider's `apply_tool_mapping` → `plugins/_protocols/three_mf/remap.remap_3mf` (see Slicing pipeline above).
**Multi-material model→tool mapping** (Project 2b — delivered): `job_printer_configs.filament_map`
maps each declared model filament to a physical tool; routing applied via `apply_tool_mapping` →
`plugins/_protocols/three_mf/remap.remap_3mf` (rewrites `paint_color` bitstreams + object `extruder` metadata; see Slicing pipeline above).
**Validation status**: built + unit-tested; live Moonraker connectivity confirmed
(`scripts/snapmaker_smoke_test.py`, reads `SNAPMAKER_IP`); test print pending.

## Live topology and neutral dispatch

See [required printer contract](../printer-interface.md#required-neutral-printer-contract-architecture-decision-2026-11-21).
`plugins/printer_topology.py` validates per-tool sizes, stable position IDs,
`m >= n`, and swapping capability. `services/printer_topology.py` publishes live
snapshots and checks dispatch assignments. v082 persists topology/configuration,
errors/revisions and the revision claimed by each job-printer config. Missing or
stale topology blocks new work without disconnecting the existing client.

Use `POST /printers/{id}/topology/refresh` (API prefix `/api/v1`) or Refresh topology
in the printer editor. Empty configured positions remain present. Sizes not
reported by firmware require explicit user configuration. The existing
`single_colour_only` setting is the printer-level single-filament policy.
Vendor file/print commands and G-code controls live in plugins; core passes
neutral selections and per-tool sizes. A refresh changes neither plugin binding
nor connection. Hardware protocol checks remain opt-in and read-only by default.

## Printer pictures (BIZ-406)

`PrinterModel.image` (plugin-relative `.png`) is the model's picture; `GET /api/v1/printers/{id}/image` serves it (`services/printer_images.py`, route in `api/routes/printer_image.py`). Fleet's Camera/Image toggle (`themis.fleet.media` in localStorage) picks `VideoTile` vs `PrinterImage` on cards. `PrinterThumb` (same picture, small, beside the name; `components/ui.tsx`) is used wherever a printer is listed without its camera: Fleet rows and timeline lanes, the printers table, edit/maintenance dialogs, queue cards and plates to clear, New Job and job-detail printer cards, dispatch explainer, printer console/files, recordings filter, schedules, analytics. Take `printing` from the printer's live status, not the job's: a job stays `printing` while its printer is paused. `PrinterModel.animation` (plugin-relative `.gif`) is the same picture with a moving print head: both `PrinterImage` and `PrinterThumb` ask for it with `?animated=true` while the printer is `printing` (not under `prefers-reduced-motion`), and the route falls back to the PNG. P1S, Centauri Carbon and U1 ship a 480x480 illustration as a `.gif` plus its first frame as the `.png`; replace both together. The other bundled PNGs are OrcaSlicer's printer cover images (`resources/profiles/<vendor>/<model>_cover.png`, 240x240); replace by overwriting `plugins/<vendor>/images/<model_id>.png`.
