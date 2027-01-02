# Data Model Reference

SQLite (WAL) via async SQLAlchemy 2.0 in `backend/app/models.py`. Core migrations run automatically at
startup via `backend/app/migrations/runner.py` (ordered versioned files in
`backend/app/migrations/v00N_name.py`; latest migration in this checkout is v050). Plugin-owned
migrations have their own registry and failure boundary. Dev DB at `<data_dir>/themis.db`. To add a
column to an existing table, create a new migration file. JSON columns store Python lists/dicts.

## Core tables

```
printers            ← jobs.assigned_printer_id, job_printer_configs.printer_id, gcode_files.printer_id,
                       printer_maintenance_state.printer_id
customers           ← projects.customer_id (SET NULL), api_keys.customer_id (CASCADE)
admin_account       (singleton id=1 — see its own section below)
api_keys            (customer_id FK? — set only on customer login sessions)
bootstrap_sentinel  (retired — no model, created by v015 only; never read or written)
uploaded_files      ← jobs.uploaded_file_id, file_tags.file_id, project_items.file_id,
                       projects.result_file_id
tags                ← file_tags.tag_id
file_tags           (junction: file_id + tag_id, both CASCADE DELETE)
orders              ← jobs.order_id (nullable), projects.order_id (nullable)
jobs                ← job_printer_configs.job_id, gcode_files.job_id, job_item_failures.job_id
job_printer_configs  ← (model_target_id, plain int → job_model_targets.id, no FK)
job_model_targets   (job_id CASCADE; v031)
gcode_files
sliced_versions     (file_id CASCADE → uploaded_files, source_file_id SET NULL → uploaded_files; v033)
plugin_configs      (plugin_id PK; enabled, settings, secrets, state JSON; v034)   — no FKs
printer_models      (id UUID PK; unique (plugin_id, manufacturer_id, model_id); v043 — see its own section)
file_machine_eligibility (file_id CASCADE → uploaded_files, model_uuid → printer_models; unique pair; v044 — see its own section)
file_links (sliced_file_id, model_file_id both CASCADE → uploaded_files; target_kind file|3mf_plate|3mf_object, target_ref '' or plate number / object id, target_label?; unique (sliced, model, target_kind, target_ref); v091, targets v098 — BIZ-392: a person's link from a pre-sliced file to a model, or for a 3MF the plate/object of it, that it prints; not a slice-cache row)
parts               (name, name_key unique = name without case/extra spaces, kind printed|purchased|assembly, part_number?, supplier?, url?, unit_cost?, notes?, default_file_id SET NULL → uploaded_files; v103: the part library)
part_files          (part_id, file_id both CASCADE; target_kind/target_ref/target_label as file_links; unique (file_id, target_kind, target_ref) = a file, plate or object makes one part; one part takes the whole of a file, plates of it or objects in it, never a mix; v103, took over v102 `file_parts`)
part_components     (assembly_id CASCADE, part_id RESTRICT → parts; quantity, sort_order; unique pair; no loops, checked by `part_library.set_components`; v103)
capability_selections (capability PK → plugin_id NULL, explicit; v040, replaced extension_slots)
plugin_schema_versions (plugin_id, version PK; plugin-owned migrations; v034)
inventory_config    (id=1 singleton; deduct_on_complete, low_stock_default_g, low_stock_overrides, low_stock_alerted; v035)
queue_config        (singleton id=1: check_interval_minutes, operator_name, snapshot_interval_seconds,
                       estimates_enabled, slice_cache_use_latest_settings)
spoolman_config     (enabled, url, api_key)
webhook_config      (singleton id=1: url?, secret?, events: JSON[str])
notification_config (singleton id=1: ntfy/discord/email — see its own section below)
projects            ← project_items.project_id, project_links.project_id, project_parts.project_id,
                       jobs.project_id
project_items       ← job_item_failures.project_item_id; group_id (plain int → project_groups.id, no FK; v059); v061 kind (stl | 3mf_object | 3mf_plate | gcode), source_ref (object id / plate), pack_rule (split | together | solo | locked), source_hash (BIZ-356)
part_sizes          (part_key PK = content hash:kind:source_ref; size_x/y/z_mm; v064, BIZ-363 Review fit check) + printers.bed_z_mm (null = machine profile height)
part_waivers        (printer_id CASCADE; unique (printer_id, part_key); part_key = file content hash:kind:source_ref — the part, across projects; v062, BIZ-365) + printers.waiver_flag_at / waiver_stop_at (0 = use the fleet's: queue_config.waiver_flag_at / waiver_stop_at, v073, 0 = off); queue_config.plate_clear_complete (`assume_good` | `ask`) / plate_clear_failed (`assume_failed` | `ask`) / pause_after_failed_prints (3; 0 = off) and printers.queue_paused_reason (v074); jobs.outcome = `reviewed` | `assumed_good` | `assumed_failed` | null (awaiting results); queue_config.default_group_strategy (v073, `pool` | `fixed`, default `pool`): the strategy a NEW print group gets (`project_groups.default_strategy`; a slicer-import group is always `fixed`) / test_print_job_id / test_print_waiver_id, queue_config.waive_after
project_groups      (project_id CASCADE; one is_default per project; v059) ← project_group_targets (group_id CASCADE; unique (group_id, target_key)); v063 max_parts (pool plate cap), queue_position (pool place in the queue, set at generate) + jobs.pool_group_id (plain int, no FK: the pool a plate was packed from; BIZ-362 — pool remaining = qty − parts on its non-cancelled jobs + failures resolved requeued/reprinted)
project_links       (junction-free child: project_id CASCADE, url, label?, sort_order, created_at)
project_parts       (junction-free child: project_id CASCADE, name, quantity, allocated, sort_order,
                       created_at — non-3D-printed hardware for the assembly, e.g. magnets/screws)
job_item_failures   (+ v060: printer_id plain int, created_at, resolution printed|requeued|held|reprinted|dropped|moved = the project failure log, BIZ-364; v087 moved_to_project_id plain int (BIZ-353); project_items.quantity_held; queue_config.part_retry_limit default 2; + v083 requeue_pending = failed qty committed with the results but not yet repacked — each pack decrements it in the transaction that queues its jobs; a retry of the report or the startup sweep `print_results.resume_pending` finishes it, GH #227)
maintenance_items       ← maintenance_triggers.maintenance_item_id, printer_maintenance_state.maintenance_item_id
maintenance_triggers    (child: maintenance_item_id CASCADE, trigger_type, amount, unit)
printer_maintenance_state (child: printer_id CASCADE, maintenance_item_id CASCADE, UNIQUE(printer_id, maintenance_item_id))
```

### file_machine_eligibility (BIZ-263)
Which printer models a **pre-sliced** G-code file (`.gcode` / `.gcode.3mf`) may be sent to: `(file_id, model_uuid, source)` with `source` =
`manual | target | equivalent | backfill`. `uploaded_files.eligibility_known` (default 0) says whether the rows are the complete set; **0 =
unknown/legacy and is never a match**. `jobs.eligibility_confirmed` records the user's explicit "send anyway" for an unknown file.
Written by `PUT /files/{id}/eligibility`, upload `eligible_model_uuids`, and `slice_saver` (target model + registry-declared
equivalents only — `PrinterModel.equivalents` in the plugin manifest, symmetric, same plugin). v044 backfills cached slices whose
machine preset maps to exactly one model; everything else stays unknown. Decision: `services/gcode_eligibility.evaluate` →
`Outcome(allowed, code, message)`, `code` = `not_applicable | eligible | equivalent | unknown_confirmed | unknown_eligibility |
incompatible | printer_model_unknown`; used by job create/edit (each printer independently; 422 incompatible, 409 unknown), make/model
target materialisation, and the queue claim (blocks the job with the message as `block_reason`).

### printer_model_slicer_profiles (v052, BIZ-294)
Which slicer **machine profile** a printer *model* uses, set once per model instead of per printer (ten identical printers need no per-printer
profile). `id, model_uuid FK printer_models, provider_plugin_id` (a `gcode.produce` plugin id, not a FK: profile names are provider-specific and a plugin
may go dormant), `nozzle_diameter_mm, flow` (`standard|high_flow`), `machine_profile` (the provider's profile **name**, what `SliceRequest.machine_preset`
carries), `is_default`. Unique `(model, provider, diameter, flow)`; a partial unique index allows exactly one `is_default` per `(model, provider)` (the API
moves the default atomically; the first mapping of a pair is the default; the default cannot be unset or deleted while other variants exist; a variant a printer
uses cannot be deleted). Hardened nozzles do not change the machine preset (filament gating only) so they are not part of the variant.
**Resolution** (`services/slicer_profiles.py`): `Printer.machine_profile_override` if set, else the model's row for the provider that will slice the printer
(`preferred_slicer_plugin_id`, then the model's `default_slicer_plugin_id`, then the brand preference, the format-pair default, and the capability default) and the printer's
`nozzle_variant` (NULL uses that slicer's default row). No row => no machine profile: the provider is
**ineligible** for that printer (`preference_ineligible` / `default_ineligible`, block reason `no machine profile for <model> <variant>`), a hard block the user fixes
under Settings → Printer models. The slice-cache key already hashes `machine_preset`, so a 0.4 and a 0.6 printer never share a slice. v052 backfills from the
printers' distinct `(model, profile)` pairs (most common = default; a differing profile becomes a variant when its name says the nozzle, else stays the raw override;
printers without a model keep the override; the provider is the printer's preferred slicer, else `laminus`) and re-keys `job_model_targets`; its `down()` restores the
per-printer profiles. Written by `/printer-models/{uuid}/slicer-profiles` and fleet import.

### Print conversion preferences

`print_conversion_defaults` stores the chosen plugin for each model input and printable output pair.
`brand_conversion_preferences` stores the preferred plugin by manufacturer ID. Configure both under Settings → Capabilities.

### printer_models (BIZ-262)
Core-owned registry: `id` (UUID4 string, **never changes**), `plugin_id, manufacturer_id, model_id` (the supplying plugin's own key, unique
together), `manufacturer_name, display_name, bed_x_mm, bed_y_mm, toolheads` (refreshed from the manifest on every sync), `enabled` (the
user's subset for setup/eligibility pickers; default true, preserved across upgrades), `declared` (False once no registered plugin
declares the key). Rows are never deleted or re-keyed; dormancy (`plugin_removed|plugin_disabled|model_removed`) is computed, not stored.
`default_slicer_plugin_id` (v079) selects the model's slicing provider. Set it in Settings → Printer models after mapping at least one profile
for that slicer. A null value follows the capability default. Fleet backups preserve the model's provider and each printer's preference.
`printers.model_uuid` points at the row (v043 backfilled from the v042 triple; set on create/identity change). Synced by
`services/printer_model_registry.sync_registry` at startup, on `GET /printer-models`, `GET /printers/types`, printer create and discover.

### printers
`id, name, printer_type` (legacy key, kept: `bambu`|`elegoo_centauri`|`snapmaker_extended`|`mock` for old rows/backups; new identity-based rows store the plugin id), `plugin_id, manufacturer_id, model_id: str?` (v042 — which plugin serves the printer and which of its declared models it is; all three set on every row after v042; create/patch validate them against the plugin manifests; a disabled/removed plugin makes the printer *dormant*, never deletes it), `connection_config: JSON`,
`default_process_profile: str?`, `single_colour_only: bool` (v057, BIZ-358) — the process preset a "Printer default" config slices with (PATCH validates it against the machine profile's compatible presets; null clears), and a flag that keeps multicolour configs (filament_map of 2+) off the printer via `filament_matching.evaluate_for_printer` (skip, never block; the unmatched sweep blocks if no printer can take it).
`slice_overrides: JSON?` (v072) — this printer's slicer setting overrides `{curated key: value}` (e.g. `{"brim_type": "outer_only"}`); lowest precedence: the 3MF's own preset changes and the job's overrides win (sent as `SliceRequest.printer_overrides`); API always returns `{}` for none; `PATCH` replaces the whole dict, non-curated/blank keys dropped.
`preferred_slicer_plugin_id: str?` (v050, BIZ-291) — the `gcode.produce` plugin this printer slices with. Null inherits the model or capability default. A dormant selection stays stored and blocks its jobs (`preference_dormant`). Set via `PATCH /printers/{id}` (422 unless the id provides `gcode.produce`). The resolved provider ID is part of every slice-cache key.
`awaiting_plate_clear: bool`, `orca_printer_profiles: JSON[str]`, `machine_profile_override: str?` (v052, BIZ-294 — the old `current_orca_printer_profile`, no longer the make/model key: an advanced raw slicer machine profile that **wins** over the model mapping, for custom presets and printers with no registered model; normally NULL), `nozzle_variant: JSON?` (v052 — `{diameter_mm, flow: standard|high_flow}`, NULL = the model's default variant; must be a variant the model has a mapping for, else 422),
`configured: bool` + `config_error: str?` (v067, BIZ-369 — set only by a passed connection test or the first live connection; only configured printers claim; a real `connection_config` change via PATCH clears it and re-tests; rows existing at v067 back-filled 1; the ORM default is False and create / fleet import store False then `printer_setup.schedule` the test),
`enabled: bool`, `queue_on: bool`, `loaded_filaments: JSON`, `build_plate_type: str?` (OrcaSlicer
`curr_bed_type` override, merged into `SliceRequest.extra_config`), `no_snapshots_while_idle: bool`
(Fleet camera-polling toggle), `bed_x_mm: float=256.0, bed_y_mm: float=256.0` (bed footprint, shown in
the printer editor and used wherever bed size matters for the UI), `lifetime_job_count: int` (accrued in
`queue_engine.handle_print_complete`, +1 per successful completion), `lifetime_print_seconds: int`
(accrued from `job.actual_seconds` in the same handler) — both feed `job_count`/`job_time` maintenance
trigger math, never reset except by construction (per-item resets live on `printer_maintenance_state`).
- `topology: JSON?`, `topology_config: JSON?`, `topology_error: str?`, `topology_revision: int=0` (v082):
  validated live tools (`id`, `nozzle_mm`) and configured positions (`id`, nullable `filament`, `reported`), plus swapping capability.
  Capacity includes empty positions and is at least the tool count. Snapshot/configuration are published atomically by
  `services/printer_topology.refresh_device` without reconnecting. Failure retains the old snapshot, records an error and blocks starts.
  Changing `nozzle_variant` also rewrites the tool sizes here and in `topology_config.nozzle_sizes_mm`
  (`printer_topology.fit_nozzle`, BIZ-456), since slicing sends both the machine profile and these sizes. With no topology yet it
  stores `topology_config.fitted_nozzle_mm` for the first read. `PATCH {fit_nozzle: true}` does the same for an unchanged nozzle.
  `job_printer_configs.topology_revision` pins the claim's revision; dispatch checks it before upload and start.
- `connection_config`: vendor creds **+ per-printer print options** (these are `connection_fields()`
  keys passed to the client ctor). Blank values are never stored (`printer_setup.strip_blank`); `ip_address` is required on create
  when the plugin's form declares it (the mock declares none) and (IP, model) is unique (409, checked in the route since the IP lives in this JSON). Elegoo: `ip_address,bed_type,bed_leveling,timelapse`. Bambu:
  `ip_address,serial_number,access_code,use_ams,bed_leveling,flow_cali,timelapse`.
- `loaded_filaments`: list of `{slot:int, filament_id:str|null, name, manufacturer:str|null, type, subtype, color:"#RRGGBB",
  filament_profile?:str|null, spoolman_spool_id?:str|null, inventory?, reported?:bool, ams_tray_id?, ams_unit?}`.
  - A slot **is a filament tuple** (`manufacturer` null = unknown, `type` = base type, `subtype` always set for a typed slot: `standard` =
    plain, `plus`, `silk`, `cf`…; empty-tool placeholders `{type:"", empty:true}` have none). Every writer (`refs.normalize_slot`) splits a
    legacy combined type ("PLA+" → PLA/plus). **Hardware wins**: `on_filament_change` replaces the whole tuple from the report and sets
    `reported: true`; only `filament_profile` and the spool binding survive. When the bound spool has several colors
    and the reported hex is one of them, `color` is the spool's and `reported_color` the hex; `spool_color` = the spool's colors as last read (both server-owned): `refs.with_spool_color`, on
    topology refresh and slot PATCH. A *reported* slot whose bound spool's material differs in
    any part known on both sides is in **conflict** (`filament_matching.conflicting_slots`, `GET /printers/{id}/slot-conflicts`): skipped for
    matching. `named_subtypes: [...]` (server-owned, set by the plugin) = `subtype` is only a default: the printer names
    just these variants (an AMS: `cf`, `gf`, `silk`…, not `plus`), so a bound spool of another variant doesn't conflict. A hand-entered slot (no `reported`) never conflicts. Matching reads only this tuple, never the bound spool's material.
  - `filament_id` = Bambu AMS material code (e.g. `"GFL99"`) or `null`; **not** a Spoolman id.
  - `filament_profile` = OrcaSlicer filament preset used when slicing with this slot.
  - `spoolman_spool_id` = optional mapped Spoolman spool id (written by EditForm/FilamentPicker).
  For AMS printers the list is **auto-synced** from the live AMS via `printer_manager.on_filament_change`
  (merge: per-slot `filament_profile`+`spoolman_spool_id` preserved; orphaned slots dropped). The Snapmaker U1
  syncs the same way from Klipper `print_task_config`, **positionally** (list index == tool index; an empty tool is a
  `{"empty": true, "type": ""}` placeholder, which the queue engine treats as not loaded; the printer is the source of truth, so the

  first report after every (re)connect replaces the stored list, keeping only per-slot `filament_profile`/`spoolman_spool_id`); for others the user sets it via Fleet / EditForm. This is what the queue engine matches a job's ask against.
`hold_kind: str?` (`external_use|alarm|halt|offline`), `hold_reason: str?`, `hold_at: str?` (v093, BIZ-414 — a Themis-placed hold: no queue claims until resumed; see `services/printer_holds.py`). `heat_watts: int?` (NULL = 350 W estimate), `power_circuit: str?` (NULL = the shared circuit) (v094, BIZ-412 power budget). `pinned_slicer_version: str?` (v096, BIZ-416 — every slice for this printer uses this engine release; NULL = the provider's default).
`schedule_id: int?` (v089, plain integer, no FK — deleting a schedule detaches its printers in code), `schedule_paused: bool` (a person switched the queue off: events ignored until `POST /printers/{id}/schedule/resume`), `schedule_last_event_at: str?` (UTC ISO of the last schedule event applied; catch-up after downtime fires only the latest later event). Replaced v028/v029 `quiet_start`/`quiet_end` (BIZ-403): v089 turned each quiet window into a schedule with the inverted window, enforced once, and dropped the columns; v029 skips them once `availability_schedules` exists.

### uploaded_files
`id, original_filename, stored_path, plates: JSON, uploaded_at`.
Library index fields (filesystem is source of truth; these cache it):
`relative_path, folder, size_bytes, content_hash, mtime: float, missing: bool, removed: bool`.
- `plates`: `[{plate_number, estimated_time(min), filament_g, thumbnail_path}]` (parsed at upload; `thumbnail_path` is a filecache key `<file_id>/thumbnails/<name>` or null, BIZ-286).
- One library row per `relative_path`: an upload that lands on the path of a row whose file is gone becomes that row's next version (links kept;
  G-code eligibility and unfinished jobs' `eligibility_confirmed` asked again), and a rename skips paths other rows hold, missing ones too.
  "A file is at that path" is not "it is this row's": ask `_owns_file` (`routes/files.py`) before moving, deleting or reusing one. A `missing` row's
  file counts only when it has the row's `content_hash`; it is back then.
- `folder` defaults to `"/"`. `missing` = lost: `library_scanner` sets it when the file can't be found. **A scan never deletes a row**: tags, links and history stay
  until a person repairs the entry (`services/lost_files.repair`: it becomes another file's entry, everything that names that file moves to it) or removes it.
  A new foreign key to `uploaded_files` must be added to one of the three lists in `lost_files.py` (a test compares them with the schema).
- `content_hash` (sha256, read again only when size or mtime changed) is how a moved file is recognised: a file at a new path, found by a scan or uploaded to
  another folder, goes to the lost entry with its content (`LibraryScanner.best_match`: same kind, then same name, then oldest), however long it was away. That goes before
  "the entry whose path this is", also where another lost file was (a scan matches all checksums first); an entry a person deleted comes last. Empty files match nothing.
- Two paths can be one file (a disk that ignores case, a link): ask the store (`ArtifactStore.identity`, `library_scanner.same_artifact`) before calling
  them two copies or deleting one. A rename that only changes case moves the entry.
- `removed: bool` (v106): a person deleted the file, and the row stays only for the jobs that printed it (`missing` too). Not lost, not in any library view
  (`UploadedFile.in_library()`; `GET /files?include_removed=true` for a job's file name); on again when the same bytes come back.
- `damaged: bool` (v101, BIZ-441): a job history file (`relative_path` starts `job-history:/`) whose bytes no longer match the
  sha256 recorded at save; never offered for cache or pack reuse. History rows are excluded from library views (`UploadedFile.in_history()`).
- File kind is derived from the name (`library_scanner.file_kind`: `3mf` | `stl` | `gcode` | `gcode_3mf`), exposed as `kind`
  in the file dict. A `.gcode.3mf` (Bambu sliced archive) is pre-sliced, not a model: its plates come from
  `Metadata/plate_N.gcode` headers + `Metadata/plate_N.png` (`three_mf_parser.parse_sliced_archive`), no thumbnail regen.

### tags
`id, name (unique), color: str ("#RRGGBB" default "#64748b"), category: str, created_at`.

### file_tags
`file_id FK → uploaded_files (CASCADE), tag_id FK → tags (CASCADE)`. Composite PK.

### orders
`id, order_type` (`customer`|`internal`), `customer, title, due_date?, notes?`, `on_hold: bool`,
`parts: JSON, amount_paid: float?, payment_status: str="unpaid"` (`unpaid|partial|paid`),
`created_at, updated_at`.
- `parts`: BoM checklist `[{id, name, qty, material, est_minutes, filament_manufacturer?, filament_type?, filament_subtype?, filament_color?}]`. No
  per-part fulfillment tracking. **Derived (not stored)**: `status` (hold if on_hold; else queued/
  in_progress/complete from linked jobs), `progress` (completed/active jobs, 0..1), `job_count`,
  `filament_cost_total` (sum of `jobs.filament_cost` across the order's non-cancelled jobs, or `null`).
- **Orders are internal-only (BIZ-186).** Customer sales and payments are recorded as *projects* (customer
  pages + the financial summary read those). `POST /orders` with `order_type="customer"` and `PATCH`ing an order
  *into* a customer order are 422; so is `POST /jobs` with an `order_id` of a customer order. Migration v032
  converted every existing customer order that had no linked project into a project (name=title, same
  customer/amount/status/due/hold, `amount_paid` → one opening payment, customer account linked when exactly one
  matches the name, `parts` kept as text in `notes`, `projects.converted_from_order_id` = provenance) and
  re-pointed its jobs; the order row stays as the project's internal job grouping — nothing is deleted. Legacy
  customer orders already linked to a project were left alone. `amount_paid`/`payment_status` on orders are
  historical and no longer feed reporting.
- Internal orders (`order_type="internal"`) are auto-created by `generate_project` and linked to a
  Project via `projects.order_id`. All jobs generated for that project also set `job.order_id`.

### jobs
`id, uploaded_file_id FK, plate_number, order_id FK?, assigned_printer_id FK?, queue_position: float?`
(float → reorder without renumber), `status, project_id FK?, block_reason: text?, overrides: JSON?,
project_item_quantities: text?, created_at, updated_at, completed_at?, outcome?, plate_objects: JSON?, skipped_objects: JSON?,
plate_closeout: JSON?, name: str(120)?` (v085, BIZ-404: the printed plate's geometry copied from its `gcode_files` row at print start; labels
skipped during the print (BIZ-396); the closeout record `{"objects": {label: {state: failed|not_printed, project_item_id,
skipped}}, "whole_plate_failed", "snapshot", "at"}`).
- `name: str?` (v107): what a person called the job (`PATCH /jobs/{id}/name`, or `POST /jobs` `name`); null = UIs show "Plate N".
- `printed_seconds: int?` (v108): the printer's own time for the finished print, warm-up and calibration included, pauses not
  (Klipper: the warm-up, read once when extrusion begins, plus `print_duration`, which leaves pauses out). Null when the printer doesn't
  report it, or Themis restarted before extrusion began, or the print was paused or unseen before its first extrusion.
  `actual_seconds` stays the slicer's estimate; totals (projects, costs, fleet analytics, wear counters) use `Job.best_seconds`.
- `overrides`: optional dict of OrcaSlicer setting overrides applied at slice time; validated against `FormatProvider.curated_settings()` (Laminus: `providers/laminus/overrides.py`). Highest precedence (with the per-target config's): job > the 3MF's own preset changes > `printers.slice_overrides`. Never stored for pre-sliced files.
- `project_id`: set when a job is created by `generate_project`. SET NULL on project delete.
- `customer_id: int?` (v100, BIZ-423; indexed, **no FK** so the column can be dropped on rollback): the customer the job is for.
  Copied from the project's `customer_id` on create/link (`services/job_customer.py`; `PATCH /projects/{id}` and
  `link_projects` re-sync a project's jobs), or set directly by `POST /jobs` `customer_id` for a job with no project (422 with
  both). Unlinking a job from its project keeps it. `DELETE /customers/{id}` nulls it.
- `print_record: JSON?` (v100, BIZ-423): what the print was made with, frozen at start by `print_record.capture` in
  `mark_printing` (model file, printer, slicing profiles + slicer `{provider,name,version}` or `presliced`, and per filament
  slot the reported type/colour, filament profile, inventory ref, `spool`). Spool details are I/O, so each linked slot starts
  `{"status":"pending"}` and the `job_started.print_record` subscriber fills it once (`recorded`, with lot +
  `weight_before_g`, or `unknown`). A retry overwrites it. Null inside an applicable section = unknown.
- `project_item_quantities`: JSON dict mapping `project_item_id → quantity_on_this_plate`. Written by project generation from the constructor's `PlateManifest` (BIZ-359: real per-plate counts; items sharing one STL are filled in item order); only a pack with no manifest, or one that disagrees with the request, falls back to the round-robin guess (logged).
- status enum: `queued|slicing|uploading|printing|paused|complete|blocked|failed|cancelled`.
- `POST /api/v1/jobs/{id}/complete-manually`: slices for a chosen printer (real slice, isolated
  directory, same pattern as `verify-slice`) then marks the job `complete` without ever printing it -
  sets `actual_filament_grams`/`actual_seconds` from the real slice, deducts Spoolman filament, and
  updates the printer's `awaiting_plate_clear`/lifetime counters as if it had really finished, all
  without sending anything to the printer connection. Fires no webhooks/notifications either way. Works
  from any non-terminal status, including `printing`/`uploading`; touches no job state until the slice succeeds (a failed slice returns 422 and leaves the job exactly as it was), and a second concurrent call for the same job gets 409. See
  `docs/superpowers/specs/2026-09-15-manual-job-completion-design.md`.

**Actual values** (set at production slice time, before the `gcode_files` row is deleted):
`actual_filament_grams: float?, actual_seconds: int?, actual_filament_breakdown: JSON?,
deduction_skipped: bool?`. `deduction_skipped` is set `True` when the queue engine can't confidently
deduct consumed filament from Spoolman (e.g. no matched spool) — see `queue_engine.py` around where
`lifetime_print_seconds` is accrued.

**Estimate values** (set by an optional background test-slice, gated by `queue_config.estimates_enabled`):
`estimate_token: int=0, estimate_status: str?` (`pending|done|failed|null`), `estimate_seconds: int?,
estimate_filament_grams: float?, estimate_filament_breakdown: JSON?, estimate_preset_label: JSON?`.

`printed_on_printer_id: int?` (v025, plain integer — no FK; `delete_printer` nulls it) — the printer the job ran on, set when it enters `printing` (and by complete-manually), never cleared; unlike `assigned_printer_id` (nulled on fail/cancel) it lets fleet analytics attribute failures. Analytics falls back to `assigned_printer_id` for pre-v025 rows.
`planned_printer_id: int?` (v090, no FK) — BIZ-397 fleet-timeline plan; see `services/planned_printer.py`. Cleared when that printer is deleted.

`not_before: str?` (v028) — UTC ISO instant before which the queue engine won't start the job (null = ASAP). The claim and resume-sliced queries skip a not-yet-due job (it does **not** block the head of the line — jobs behind it run), offline printers don't pre-slice it, and the engine's idle wait is capped at the earliest future `not_before` (`_seconds_until_next_schedule`) so it starts on time. Set on `POST /jobs {not_before}` or `PATCH /jobs/{id}/schedule` (queued/blocked only, else 409; null clears + wakes the engine).

`filament_cost: float?` — manually-entered cost of the filament used for this job (never computed from
Spoolman pricing), for future profit/loss reporting. Set via `PATCH /api/v1/jobs/{id}/cost`; not touched
by any other route. Summed (non-null values only) into `filament_cost_total` on the linked order
(`orders.py::_derive`) and on the linked project (`projects.py::_project_progress`).
`queue_engine.spawn_estimate(job_id)` → `run_estimate` → `_do_run_estimate` runs a geometry-only test
slice off the queue's normal path and writes the result back with a `WHERE estimate_status='pending' AND
estimate_token=:token` guard — `estimate_token` is bumped on every re-request (job edit, unblock) so a
slow/stale estimate task can never clobber a newer one's result; a mismatched token on write is a no-op,
not an error. `estimate_filament_grams` (falling back to the plate's parsed `filament_g` when no
estimate exists yet) is what `spool_check.check_spool_sufficiency` compares against a bound spool's
remaining weight for the low-stock warning (see `backend.md` § Services, `spool_check.py`).

`jobs.id` is `INTEGER PRIMARY KEY AUTOINCREMENT` (v054): an id is never handed out again, so an id in an old event, webhook or log can only mean that job.
After a print has started (`printing`) only a user action clears `assigned_printer_id`; a print the printer ended in failure keeps it (terminal, not reserved).

### job_details  (v055 — generic job detail fields)
`job_details{id, job_id FK jobs(id) ON DELETE CASCADE, field:str(64), origin:str(64) (a plugin id or "core"), status:"ok"|"unsupported", value: JSON?, updated_at}`,
unique `(job_id, field, origin)`. Written by the job reporter in the same transaction as the state change and by plugins through the details writer; read
with `services/job_details.get_details`. Names and values are not enforced. Standard printer fields: `print_start_time`, `print_end_time`, `result`,
`print_seconds`, `filament_usage`, `blocked_reason`; core also writes `failure_reason` and `last_failure` (`{reason, printer_id, at}`, a dead printer).
- `print_snapshot` (origin `core`): what the job printed with, written by `queue_engine.mark_printing` in the same commit as `status=printing`
  (`services/print_snapshot.capture`; a failure to build it is logged and never blocks the start): `{printer_id, printer_name, model_uuid,
  process_profile` (resolved: the printer's default when the config has none, "" for a pre-sliced file), `job_overrides, config_overrides,
  filament_map, filament_profile, filaments:[{model_filament, slot, manufacturer, type, subtype, color}]` (the slot plan's slots),
  `item_asks:{<project item id>: {manufacturer, type, subtype, color}}}` (each carried item's ask at print time, so a later edit cannot
  move it to another printed colour). Read by `services/reprint.py`; a later print attempt overwrites it.

### job_printer_configs  (one row per (job, eligible printer))
`id, job_id FK, printer_id FK, print_profile` (orca process preset; `""` = "Printer default", resolved at slice time to `printers.default_process_profile` by `queue_engine.effective_process_profile`; a printer with neither is skipped at claim like a filament mismatch, and the unmatched sweep blocks the job when no printer can run it), `filament_profile?` (legacy /
manual-type fallback; the *authoritative* orca filament preset for slicing now lives on the printer's
loaded-filament slot), `ask_manufacturer?, ask_type?, ask_subtype?, ask_color?` (v053: the job's filament **ask** tuple →
matched against `printer.loaded_filaments`; NULL = undefined; subtype is required whenever type is set), `tool_index?` (nullable int,
0-based physical tool/slot; `None` = match by the ask), `slot_plan?` (JSON `[{model_filament, slot}]`, written when a printer claims the
job: the slots it prints from),
`filament_map?` (JSON, nullable), `slice_failed: bool, slice_error: text?`,
`model_target_id?` (v031; set on rows materialized from a `job_model_targets` row, null = explicit pick).
- `ask_*` = the eligibility "ask" (see `services/filament_tuple.py`, `services/filament_matching.py`). The pre-v053 columns
  `filament_type`/`filament_color` (`server_default="any"`), `filament_id`, `material_provider`, `material_ref` remain as history and are
  neither read nor written. API fields: `filament_manufacturer/filament_type/filament_subtype/filament_color` (`_filament_ask.py`
  normalises blank and the legacy `"any"` to undefined and 422s a type without a subtype). Same columns on `job_model_targets` and
  `project_items`. `slice_failed` blocks the job on that printer until cleared (by `unblock` or `updateJobConfigs`).
- `tool_index`: when set, that slot is used directly (its content is not matched; it must be loaded and not in conflict).
- `filament_map`: multi-material model→tool mapping. Shape: `[{model_filament: int (1-based),
  tool_index: int (0-based)}, …]`; `null` = single-material (no remap). When set, queue passes
  loaded slots ordered by tool as N `filament_presets` and forwards the map into `SliceRequest`;
  `_mapped_tools_loaded` gates eligibility on every mapped tool having a loaded filament.

### maintenance_history  (v092 — BIZ-413)
One row per mark-done: printer, item, done_at, note, and the printer's print hours / job count then. `printer_maintenance_state.snoozed_until` (v092) lifts a maintenance hold until that time.

### backup_config  (v095 — BIZ-415)
Singleton id=1: scheduled full backups on/off, interval, archives to keep, folder (NULL = `<data>/backups`), include library files, last run time / error. (v097 dropped `include_credentials`: backups never hold credentials.) Read by `services/backup_schedule.py`.

### sliced_versions  (v033 — slicing cache, BIZ-189)
> Moving out of the library into the job history store in BIZ-441 (always saved, write-once, hash-checked) — see `backend.md` § Job history storage. The library-file layout below is current until then.

`nozzle_sizes_mm: JSON?` (v082) records the ordered per-tool sizes used to create the artifact. NULL means legacy/unknown, not a guessed model default. Explicit selection and claim reject unknown or mismatched vectors; source models must be resliced. Fleet backup/import preserves `printers.topology_config` while reacquiring current topology after restore.
A cached slice: library file `file_id` (a `.gcode` / `.gcode.3mf`, UNIQUE, CASCADE) is what model `source_file_id`
(SET NULL — the version then stands alone) sliced to. Key fields: `source_content_hash, plate_number, machine_preset,
process_preset, filament_presets: JSON[str] (ordered), extra_config: JSON (bed type + job overrides, exactly the
`SliceRequest.extra_config`), tool_index?, filament_map?, artifact_kind (gcode|gcode_3mf)` + the slicing provider's plugin id
(always hashed since v051/BIZ-291, which rewrote every saved key). The producing plugin ID is stored in `provider_plugin_id`
since v078. The migration attributes a legacy version to Laminus when its existing key confirms that identity and leaves other
legacy producer IDs unknown.
→ `cache_key` = sha256 of their canonical JSON (`services/slice_cache.cache_key` over `CacheKeyInputs`; filament colour is deliberately **not** in it,
nor is the engine version). Non-key:
`preset_content_hash?` (sha256 of the sidecar's merged config for those presets) + `slicer_version?` (the producing provider's engine
version, Laminus `/api/v1/health` `orca_version`; for a printer pinned to a release (v096 `slicer_pinned: bool`, BIZ-416) the pin — such versions key apart via `CacheKeyInputs.slicer_version_pin`, hashed only when set, and a default upgrade never makes them stale) → **stale** when either differs now (`slice_cache.staleness`; unknown when the sidecar is
unreachable); `filament_type/color` (display + default ask), `estimated_seconds, filament_grams, filament_breakdown?`,
`created_from_job_id?` (plain int), `created_at`. The display name is the library file's name.
The link lives only in the DB (the filesystem stays the source of truth for the files themselves): a cached file moved
by hand keeps its row/version (hash-matched move), deleted by hand goes `missing` (excluded from lookups) and comes
back if it reappears, **edited** by hand (hash changes on rescan) is detached (`source_file_id` NULL, logged
`event=version_detached`), and a gcode dropped in by hand or a rebuilt DB has no version link. Recovering a version
from OrcaSlicer's `; CONFIG_BLOCK_START` header was considered and not done: the header names presets but not the
model bytes it was sliced from, so the key (which hashes the source model) can't be rebuilt reliably.
Raw `.gcode` thumbnails come from the embedded `; thumbnail begin WxH` PNG (largest), else the source model's plate
thumbnail (file dict only).

Job columns (v033): `save_slice: bool`, `save_slice_name?` (save this job's production slice as a version — since BIZ-441
every fresh model-job slice is saved whatever the flag; `services/slice_saver.py` writes the artifact to the job history store
(`job-history:/slices/<source_id>/…`) + a `sliced_versions` row; a
same-key version for that model is never duplicated; failures are logged/recorded, never fail the job),
`allow_cached_slice: bool` (print a matching version instead of slicing when claimed — `queue_engine._use_cached_slice`
builds the key from the exact `SliceRequest`, takes the newest present same-key version for that model, reslices a stale one
unless the policy pins it, stages a private copy; any lookup error just slices), `sliced_version_id?` (plain int —
the version it printed), `slice_cache_info: JSON?` (latest decision `{decision: hit|miss, reason?, at, cache_key,
source_content_hash, sliced_version_id?, cached_file_id?, cached_file_hash?, preset_content_hash_stored/current?,
slicer_version_stored/current?, stale?, stale_reasons, policy: use_latest|pin_cached, gate?: laminus_down (claimed on this
version while Laminus was down — BIZ-201), save?: {outcome:
saved|duplicate|failed, sliced_version_id?, cache_key, file_id?, error?, at}}`). `uploaded_files.pack_recipe_hash?`
(project packs). `queue_config.slice_cache_use_latest_settings: bool = True` (on: automatic reuse reslices a stale
version; off: it still prints, flagged stale). Every decision also logs one line `slice_cache event=<lookup|
hit_slice_skipped|miss|saved|save_duplicate_skipped|save_failed|pack_reused|pack_new> key=value …` on logger
`app.services.slice_cache` (`grep slice_cache` in `docker compose logs themis`).

`jobs.slice_warnings` / `sliced_versions.slice_warnings: JSON[str]?` (v104): what the slicer warned about (Laminus job
`warnings`, e.g. a repaired broken mesh) for the G-code the job prints; a cache hit copies the version's; null = nothing.
A warned slice holds the print by default (v105): `jobs.hold_on_warning` is the job's own choice, NULL = follow
`projects.hold_on_warning` (default on), on without a project. A held slice stays `sliced` with `jobs.warning_held` set, its printer takes other work, and
`POST /jobs/{id}/release-warning-hold` lets the parked G-code print (no re-slice). Deleting its printer requeues it.

### gcode_files
`id, job_id FK, printer_id FK, path, filament_grams: float?, estimated_seconds: int?, plate_objects: JSON?` (v085).
- `plate_objects` (BIZ-404): the artifact's labelled objects + footprints + bed (`{"bed": {width, depth, origin{x,y}}|null,
  "objects": [{label, footprint: {polygon}|null}]}`), from `FormatProvider.parse_plate_objects`; null when it has none.
- `filament_grams` / `estimated_seconds`: parsed from the gcode header after slice completes (OrcaSlicer
  emits `; filament used [g] = X` and `; estimated printing time = Xh Xm Xs`).
  Exposed on `GET /api/v1/jobs/{id}/details` as `filament_grams` / `estimated_seconds`.
  Aggregated per-project in the project dict as `filament_grams` / `estimated_seconds`.
  Row deleted when print completes or job is cancelled.
- `slicer: JSON?` (v100, BIZ-423): `{provider, name, version}` of the slicer that produced it (`slice_cache.slicer_identity`,
  from the provider's health; a pinned version wins); null for pre-sliced files. Feeds `jobs.print_record`.
- `slice_inputs: JSON?` (v033) — the slicing-cache key inputs this artifact was sliced from (null for pre-sliced files /
  uncacheable sources), so a job flagged "save" after slicing can still be saved.

### job_model_targets  (v031 — "any printer of this model"; keyed by model since v052)
`id, job_id FK (CASCADE), model_uuid? FK printer_models` (NULL = "Any printer", v058 / BIZ-357: covers every printer, including ones with no registry model and ones added later; `model_targets.targets_printer`) (BIZ-294; was `machine_profile`, the printers' machine preset — a printer's model is `printers.model_uuid`, so printers of one model with different nozzles share a target),
`print_profile, filament_profile?, ask_manufacturer?, ask_type?, ask_subtype?, ask_color?` (the ask tuple, as on `job_printer_configs`),
`filament_map?` (never slot-pinned: `tool_index` is rejected, slots differ per printer).
Persistent intent; `services/model_targets.py` **materializes** it into per-printer `job_printer_configs`
rows (at create/PATCH via `materialize_job`, and every queue cycle in `_try_claim_for_printer` via
`sync_targets_for_printer`), so the claim query / slicer / estimates keep reading configs by (job, printer).
Sync adds rows for printers added or re-profiled later and removes rows for printers that no longer match —
only for `queued`/`blocked` jobs. An explicit per-printer config wins over a target for the same printer.
`slice_failed` stays per printer. Unique `(model_target_id, printer_id)` where not null, and unique `(job_id, printer_id)` on the configs table
(v031 de-duplicates first). A target's `filament_profile` is a real preset or null (never the type/"any"). API: `model_targets`
on `POST /jobs`, `PATCH /jobs/{id}/configs` (either list may be empty, not both), `GET /jobs[/{id}/details]`,
`POST /projects/{id}/generate` (`eligible_model_uuids`; `eligible_any_printer` adds one Any-printer target per job). Job responses add `model_label` ("<manufacturer> <model>").

### printer_alarms (v030)
`id, printer_id (FK → printers, ON DELETE CASCADE), code, severity ('info'|'warning'|'error'|'fatal'), message, source ('hms'|'klipper'|'sdcp'), help_url?, first_seen, last_seen, resolved_at?, acknowledged_at?`. A row is *active* while the printer keeps reporting `code` (`resolved_at` null); it resolves when the report stops and is kept as history (resolved > 90 d purged at startup). A code that returns is a new row. `acknowledged_at` only silences badges/the unacknowledged list. `queue_config.alarm_min_severity` (default `warning`) filters `printer.alarm` webhooks/notifications. Bambu `hms` severity = `code >> 16` (1 fatal, 2 error, 3 warning, 4 info).

### plugin_configs / capability_selections / plugin_schema_versions  (v034 plugin host BIZ-205; v040 selections)

`plugin_configs{plugin_id PK, enabled, settings JSON, secrets JSON (write-only through every API), state JSON
{last_error?, last_error_at?, last_ok_at?}, updated_at}`; `capability_selections{capability PK, plugin_id?, explicit}` (v040; replaced `extension_slots`, mapping
`filament_inventory` → `inventory.filament`, old rows `explicit=1`) — a provider serves a capability iff the row names it, it is
`enabled` and its requirements are met (`explicit=0` = auto-selected as the sole enabled provider; a NULL plugin with `explicit=1`
is a remembered "None"). v040 also dropped `installed_plugins.kind`; its `down` only drops the selection table; `plugin_schema_versions{plugin_id, version, name, applied_at}` PK(plugin_id, version).
Plugin-owned tables are prefixed with the plugin's `table_prefix`; they may FK *to* core tables, never the reverse.

### inventory_config  (v035 — provider-agnostic inventory settings, BIZ-215)

Singleton `id=1`: `deduct_on_complete: bool = true`, `low_stock_default_g?: float`, `low_stock_overrides: {"<provider>:<material_ref>": grams}`,
`low_stock_alerted: ["<provider>:<spool_ref>"]` (spools already alerted while below threshold). Created lazily on first use. v035 also moved
the Spoolman integration onto the plugin host: `spoolman_config` → `plugin_configs('spoolman')` (+ the provider selection), thresholds re-keyed with the
`spoolman:` namespace, and `inventory:read/write` granted to every key holding the matching `spoolman:*`/`settings:*` scope. **`spoolman_config`
is kept but no longer read or written** (dropped in a later cleanup release).

### Provider-namespaced inventory refs  (v036 — BIZ-217)

`printers.loaded_filaments[].inventory = {"provider": "<plugin id>", "spool_ref": "<ref>"}` (never `filament_id`: that is a Bambu AMS tray code);
`material_provider` + `material_ref` (TEXT, NULL) were added to `job_printer_configs`, `job_model_targets`, `project_items` and
`orders.parts[]` — **superseded by the filament tuple (v053): a job's ask no longer references a material; those columns are history and
`refs.material()` is gone.** The slot binding below is unchanged. **Dual-write for one release:** the legacy `spoolman_spool_id` / `filament_id` are still written (mirrored while the provider
is Spoolman; `filament_id` stays NULL for any other provider) because old frontends, API clients and AMS reports keep writing the old keys, so
every writer goes through `services/inventory/refs.py` (`PATCH /printers`, printer create, fleet import, `printer_manager.on_filament_change` — which
now preserves *all* Themis-owned slot keys —, job configs/targets, project items + generation grouping, order parts). Conflicts resolve by what
changed vs the stored slot (an edited `inventory` wins; otherwise an edited legacy key wins). **A new client must send `inventory: null` to unbind** (omitting the key leaves the stored binding); the legacy key is kept an int when numeric. A ref whose provider is not active is *unresolved*
(never applied to another provider). Backfill: `('spoolman', CAST(filament_id AS TEXT))`.

### Deduction model  (v037 — BIZ-218)

`job_spool_snapshots{job_id FK CASCADE, printer_id, provider, spool_ref, pre_weight_g?, source live|pending|cached|missing, taken_at}` UNIQUE(job, provider, spool).
`inventory_pending_writes{provider, spool_ref, target_g, job_id?, printer_id?, source queue|manual_complete, created_at, attempts, last_attempt_at, last_error, status pending|conflict|applied|superseded|discarded, pre_weight_g?, conflict_current_g?}` (v041) — the outbox (absolute targets only; applied/superseded/discarded rows pruned after 30 days). `pre_weight_g` = the weight the target was computed from: before sending, the flush reads the spool and HOLDS the write as `conflict` (+ `conflict_current_g`, event `inventory.weight_conflict`) if the provider's weight is none of the expected ones (chain start, any chain target; ±0.5 g); null = legacy row, no check.
`inventory_spool_status{provider, spool_ref PK, tracking suspended, reason, since, job_id?}`. `jobs.deduction_note TEXT?` says why `deduction_skipped` is true. Events `inventory.tracking_unavailable` / `inventory.tracking_restored` (webhook + notification channels, like `spool.low`).

### Local inventory tables  (plugin migration v001 of `local_inventory` — BIZ-222)

Plugin-owned (`local_inv_*`, tracked in `plugin_schema_versions`, created at startup even if the plugin is never enabled; nothing in core references them). `local_inv_materials{id AUTOINCREMENT, name, material?, vendor?, color_hex?, density?, diameter?, profile_links JSON {preset:[profiles]}, archived, created_at, updated_at}`; `local_inv_spools{id AUTOINCREMENT, material_id FK→materials RESTRICT, label, location?, initial_g?, remaining_g?, archived, …}`; `local_inv_weight_log{id, spool_id FK→spools CASCADE, old_g?, new_g?, source create|set_remaining, at}` (one row per weight change, written in the same transaction). Archiving is reversible and never cascades; ids are never reused, so a ref stays unambiguous. Switching the active provider away keeps the data.

### inventory_cache  (v038 — BIZ-219)

`inventory_cache{provider, kind spools|materials, payload JSON, fetched_at}` PK(provider, kind): the last successful list of a `REMOTE` provider (DTO fields without `raw`), written after every live list/sync (skipped when unchanged) and served stale when the provider is unreachable, across restarts. A successfully applied outbox write patches the cached spool's weight. Never written for non-REMOTE providers. Outage state lives in `plugin_configs.state`: `disconnected_since`, `disconnect_alerted_at` (cleared on the next successful sync). Events `inventory.disconnected {provider, since, pending_count}` (once per outage, after the plugin's `max_disconnect_minutes`) and `inventory.reconnected {provider, since, flushed, pending_count}`.

### queue_config / spoolman_config / webhook_config / notification_config
`queue_config{check_interval_minutes:int=5, printer_dead_after_minutes:int=30 (v056; 0 = never), operator_name:str?, snapshot_interval_seconds:int=2,
estimates_enabled:bool=False, slice_cache_use_latest_settings:bool=True, hold_alarm_severity:str? (v093; NULL = alarms never hold), hold_on_print_halt:bool=False, hold_offline_minutes:int=0, hold_on_external_use:bool=True, max_heating_printers:int=0, max_heating_watts:int=0 (v094; 0 = no limit), heating_timeout_minutes:int=15}`. `estimates_enabled` gates the background test-slice estimate pipeline
(see `jobs` § Estimate values above); flipping it off does not clear already-computed estimates.
Managed via `GET/PUT /api/v1/settings/queue`.

`spoolman_config{enabled, url?, api_key?, sync_interval_minutes:int=15, last_sync_at?, last_attempt_at?,
last_sync_error?, last_sync_error_code?, low_stock_default_g?: float, low_stock_overrides?: {filament_id: grams},
low_stock_alerted?: [spool_id] (v026)}`. The low-stock trio drives `spool.low` alerts (`services/spool_alerts.py`; managed via
`GET/PUT /api/v1/spoolman/low-stock`; `low_stock_alerted` is service-written state). Managed via `GET/PUT /api/v1/settings/spoolman`,
`POST /api/v1/settings/spoolman/test`. The last four sync-status fields are written only by
`spoolman_sync.record_sync()` (called by the manual `POST /api/v1/spoolman/sync-now` and by
`spoolman_sync.SpoolmanSyncLoop`'s periodic background sync, paced by `sync_interval_minutes`); a
successful sync always clears `last_sync_error`/`last_sync_error_code`. Read via
`GET /api/v1/spoolman/sync-status` — used by the App shell's status-indicator bubble (green/red/orange
for success/fail/stale, stale = last successful sync more than 2 intervals old) and by the Spoolman
settings page's sync-details panel.

`webhook_config` (singleton id=1): `{url:str?, secret:str?, events:JSON[str]}`. When `url` is set, the
queue engine fires a signed `POST` on `job.complete`, `job.failed`, and `job.blocked` events (filtered by `events`
list — **empty stored list means all**; `PUT` with `events: []` disables the destination instead). Signature header: `X-Webhook-Signature: sha256=<hmac-sha256>`.
Managed via `GET/PUT /api/v1/settings/webhook`.

`notification_config` (singleton id=1) — **legacy since v048 (BIZ-252), no longer read or written.** Migration v048 copied each configured channel into the `plugin_configs` row of its plugin (`notify_ntfy`, `notify_discord`, `notify_email`): enabled flag, settings (server/topic/priority, host/port/user/from/to, `events` allow-list) and secrets (the Discord webhook URL, the SMTP password) preserved; an untouched channel got no row (the plugins are default-enabled with an empty `events` list, which sends nothing). The table stays for downgrade safety.

### availability_schedules  (v089 — BIZ-403)
`name`, `start_time` / `end_time` (`HH:MM` in `queue_config.timezone`, never equal; end < start wraps midnight), `created_at`. A schedule is two daily events, not a held state: the start event turns each assigned, unpaused printer's queue on, the end event turns it off with reason `Off schedule: <name>`; neither touches a printer Themis paused for a safety reason (a `queue_paused_reason` not starting "Off schedule"). Failed prints still count toward `pause_after_failed_prints` while a printer is off-schedule (the safety reason replaces "Off schedule"); renaming a schedule rewrites its off-schedule printers' reason; fleet backup/import carries schedules by name. Fired by `QueueEngine._availability_pass` (start of each cycle; conditional UPDATE so a concurrent manual change wins); the loop's sleep is capped at the next event. Assigning, resuming or re-timing (re-timing skips paused schedules) stamps `schedule_last_event_at` = now (`apply_now` also enforces the current window). Schedules govern queue pulls only; direct prints are never blocked. An off-schedule printer (queue off with an "Off schedule" reason) still slices its next job ahead (status `sliced`) once its next start event is within `schedules.SLICE_AHEAD` (60 min) when online (any time when offline), and not while `awaiting_plate_clear`, which starts at the next start event; a queue switched off by hand does not. `queue_config.timezone` (v089, IANA, default the server's zone at migration time else UTC) is the clock for schedules and timeblocks; changing it re-stamps every scheduled printer to now.

### timeblocks  (v088 — priority timeblocks, BIZ-402)
Fleet-wide recurring windows: `name`, `days` (JSON list, 0 = Monday — the day the window *starts*), `start_time` / `end_time` (`HH:MM` in `queue_config.timezone`; end ≤ start wraps past midnight, end == start = 24 h), `long_job_minutes` (default 240), `enabled`. While one is active (`services/timeblocks.py::active_block`: the active one with the lowest threshold) the queue claims jobs estimated at ≥ `long_job_minutes` ahead of queue order (estimate: a `done` test-slice estimate, else the plate's parsed `estimated_time`; no estimate = never boosted; a plate parsed without one stores 0). Only a `queued` job whose config on that printer isn't `slice_failed` is boosted, so head-of-line blocking still applies at its real position. On DST change days a window inside the skipped hour doesn't happen and one in the repeated hour runs twice. Short jobs and pools keep queue order behind them and still run when no long job fits; a long job may run past the window's end.

### Job costing (v028): cost_config, project_labor, printers.machine_rate_per_hour, project_parts.unit_cost
A project's real cost = **filament** (manually entered `jobs.filament_cost`) + **machine** (each *completed* job's
`actual_seconds` × the rate of the printer it ran on: `printers.machine_rate_per_hour` if set, else the shop rate) +
**labour** (`project_labor.minutes` × shop labour rate; rows: `project_id` CASCADE, `minutes`, `logged_on`, `note?`)
+ **parts** (`project_parts.quantity × unit_cost`, parts with no cost add nothing). `cost_config` is a singleton
(`machine_rate_per_hour`, `labour_rate_per_hour`, default 0) managed at `GET/PUT /api/v1/settings/costs`. Rates are
applied **live**, never snapshotted: changing one re-prices past jobs. `services/job_costs.py` computes it
(`compute`, `costs_by_project`); `GET /projects/{id}` carries `costs {filament, machine, labour, parts, machine_hours,
labour_hours, total}`; customer financial `expenses`/`profit` use the total and each window adds `expense_breakdown`.
Labour log: `/api/v1/projects/{id}/labor` (`routes/labor.py`, `projects:read`/`write`). Machine time uses the slicer's
`actual_seconds` (not measured) and the printer in `assigned_printer_id`.

### project_payments (v024)
`id, project_id FK → projects (CASCADE), amount: float (>0), received_on: "YYYY-MM-DD" (day the money
arrived; not in the future), method: cash|card|bank_transfer|check|other, note?, created_at`. CRUD at
`/api/v1/projects/{id}/payments` (`routes/payments.py`, scopes `projects:read`/`projects:write`); cross-project
history at `GET /api/v1/customers/{id}/payments` (newest first, adds `project_name`). v024 back-fills one
"opening balance" payment per project with `amount_paid > 0`, dated the project's creation day. Customer
financial **revenue is cash-basis** — payments count in the windows containing `received_on`; projects with no
payment rows fall back to their creation date; expenses/billed/outstanding/`project_count` stay bucketed by
project creation date.

### projects
`id, name, customer:str="", order_type:str="internal"` (`"customer"`|`"internal"` — same vocabulary as
`orders.order_type`, but this is the project's own field, not a copy of the linked order's), `on_hold:
bool, due_date?, machine_uuid?, process_uuid?, notes?, result_file_id FK?, order_id FK?, source_app?,
source_user?, source_layout_id?, share_token? (unique), share_token_created_at?, amount_paid: float?,
price: float? (v023), payment_status: str="unpaid"` (`unpaid|partial|paid`), `stage: str="queued"` (`draft|planning|queued`),
`customer_id FK?` (owning customer account), `created_at, updated_at`.
- `stage`: `draft` (customer request; `generate` → 409) → `planning` (staff can generate jobs; queue
  engine won't claim them) → `queued` (jobs claimable). Forward-only via `POST /{id}/promote`. Staff/API
  creates default `queued` (pre-stage behavior); customer portal creates `draft`. Queue filter lives in
  `queue_engine._try_claim_for_printer` (jobs with no project always claimable).
- Full CRUD at `/api/v1/projects`. Created by Themis UI (Project Builder) or by Ordinus
  (`source_app="ordinus"`, `source_layout_id=<ordinus BOM id>`).
- `customer`/`order_type`/`on_hold`/`due_date` are the project's own customer-facing fields (set/edited
  directly via the Project Builder), independent of whether it's linked to an `orders` row.
- `amount_paid`/`payment_status`: **derived from `project_payments`** once a project has any payment row
  (`services/payments.py`: unpaid = nothing received; paid = received ≥ `price`; else partial; no price →
  partial). `PATCH` that *changes* either field → 409 while payments exist (echoing current values is fine); with no payment rows they stay manually
  settable (legacy API clients such as Ordinus, and "marked paid, no amount"). Adding the first payment
  adopts a hand-entered `amount_paid` as an opening payment; creating a project with `amount_paid>0` records
  it as one too; a `price` change re-derives the status; deleting the last payment resets to unpaid/null.
  Independent of the linked order's own copy.
  `filament_cost_total` (derived, not stored — `projects.py::_project_progress`) sums `jobs.filament_cost`
  across the project's jobs, alongside the existing `actual_filament_grams`/`actual_seconds` aggregates.
- `price_visible: bool` / `quote_accepted_at?` (v027): staff-controlled flag for showing the quote in the customer portal (`PATCH /projects/{id} {price_visible}`; the project page has a "Show price to customer" checkbox) and when the customer accepted it (`POST /api/v1/customer/projects/{id}/quote/accept`: idempotent, moves a `draft` to `planning`, 409 with nothing visible; cleared when `price` later changes). The portal's `quote` ({price, paid, balance, accepted_at, payments[{id, received_on, amount, method}]}) is `null` unless `price_visible` and a price exist, and never carries costs, profit, filament spend or payment notes.
- `price` (v023): quoted total. Outstanding balance = `max(price - amount_paid, 0)` unless
  `payment_status == "paid"`; no price → no known balance. Responses also carry derived
  `customer_name` (the linked `customers.name`, or null).
- `order_id`: set by `generate_project` — the internal `orders` row that groups all generated jobs for
  fulfillment tracking. `NULL` until the project is first generated. Not the same thing as the
  project's own `order_type` field above.
- `share_token`/`share_token_created_at`: public share-link state, `NULL` = not shared. Managed via
  `GET`/`PUT`/`DELETE /api/v1/projects/{id}/share` (scope `projects:share`, distinct from
  `projects:write` — see `docs/agent/conventions.md` § Invariants). `PUT` always generates a fresh
  token (create and regenerate are the same operation); `DELETE` clears it (revoke). Read via the
  unauthenticated `GET /api/v1/public/projects/{token}` in `app/api/routes/public.py`, which returns
  exactly: `name, due_date, on_hold, items[{name, quantity, quantity_completed}],
  parts[{name, quantity}], links[{url, label}], jobs_total, jobs_complete,
  estimate_seconds_remaining, updated_at` — nothing else. If a review of `public.py` finds a field in
  its response not in this list, that's a leak, not a stale doc; update this list only when the route's
  own field set intentionally changes.
- `machine_uuid`/`process_uuid`: kept for backward compat with the legacy pre-generate-flow; not shown
  in the current UI.
- `result_file_id`: legacy single-result pointer from pre-generate-flow projects. Cleared when
  `generate` is called.

### project_items
`id, project_id FK (CASCADE), file_id FK (RESTRICT), quantity, quantity_completed, quantity_failed,
ask_manufacturer?, ask_type?, ask_subtype?, ask_color?, color_hex:str="#FFFFFF"
(legacy), sort_order` (the pre-v053 `filament_type/color/filament_id/material_*` columns are history).
- One row per STL file in the project. `quantity` = how many copies to pack.
- `quantity_completed`/`quantity_failed` are updated as jobs for this project complete.
- `library_part_id` (v103, plain int, cleared by `part_library.remove`): the library part the item was brought in as; also set by `items/save-parts` (`file_parts.save_items`); null = a file that is no part, or not saved as one yet.
- `ask_*`: the item's own filament ask tuple, same convention as `job_printer_configs` above (generation groups items by the tuple and
  copies it onto the generated jobs). `color_hex` is a legacy OrcaSlicer-era field kept for backward compat with pre-v005 rows; not the
  current color source.

### project_links
`id, project_id FK (CASCADE), url, label?, sort_order, created_at`.
- User-defined URLs attached to a project (e.g. a spec doc or reference link). Full CRUD at
  `/api/v1/projects/{project_id}/links`. Rendered read-only on `ProjectDetailScreen`.

### project_parts
`id, project_id FK (CASCADE), name, quantity, allocated: bool, sort_order, created_at`.
- Non-3D-printed parts needed to complete the project's assembly (e.g. "3mm magnet" ×5, "M3 screw" ×2)
  — lets a project encapsulate a full BOM, not just the printed pieces. `allocated` is a manual
  yes/no flag the user sets to record that stock has been set aside for this project (no automatic
  inventory tracking). Full CRUD at `/api/v1/projects/{project_id}/parts`
  (`GET`/`POST` list+create, `PUT`/`DELETE /{part_id}`). Editable on `ProjectBuilderScreen`; the
  `allocated` checkbox is also toggleable directly from `ProjectDetailScreen` (optimistic update via
  `PUT .../parts/{id}`).
- `library_part_id` (v103, plain int as on `project_items`): the library part it is. A *printed* one came in without a file:
  responses say `needs_file`, Review notes it (never blocks), the Builder offers "Print it".

### job_item_failures
`id, job_id FK (CASCADE), project_item_id FK (CASCADE), quantity_failed, quantity_on_plate, quantity_not_printed` (v085).
- Written when a job fails to record how many of each project item were on that plate.
- `quantity_not_printed` (BIZ-404): parts marked "did not print" at closeout. Requeued like failures, never counted as one
  (retry limit, waivers and the failure log filter on `quantity_failed`); succeeded = on plate − failed − not printed.

### maintenance_items
`id, name, scope` (`"general"` | `"model"`), `machine_vendor: str?, machine_model: str?` (set only when
`scope="model"`, matched against `GET /printers/orca-machine-catalog`'s `vendor`/`printer_model` —
**not** `printers.printer_type`, which is too coarse), `enabled: bool, notes: str?, created_at, updated_at`.
- Full CRUD at `/api/v1/maintenance/items`. A `"general"` item applies to every printer; a `"model"` item
  applies only to printers whose resolved `(vendor, printer_model)` matches exactly.

Item `can_hold: bool` (v092, BIZ-413): when on, the item holds the printer's queue once overdue (else it only warns).

### maintenance_triggers
`id, maintenance_item_id FK (CASCADE), trigger_type` (`"calendar"` | `"job_time"` | `"job_count"`),
`amount: float, unit: str?` (`"hours"|"days"|"weeks"|"months"`, calendar-only — `null` otherwise).
- One item has 0+ triggers; due-ness is `any()` across them (`maintenance_service.evaluate`) — the
  item is due the moment the *first* trigger crosses its threshold, not all of them. Replaced wholesale
  (delete-all/recreate-all) via `PUT /api/v1/maintenance/items/{id}/triggers`, not diffed in place.

Trigger `hold_after: float?` (v092): how far past due (trigger's own unit) before a `can_hold` item holds; NULL = as soon as due.

### printer_maintenance_state
`id, printer_id FK (CASCADE), maintenance_item_id FK (CASCADE)` with `UNIQUE(printer_id,
maintenance_item_id)`, `last_done_at: str, baseline_job_count: int, baseline_print_seconds: int`.
- Lazily created on first `compute_due_status` evaluation for a (printer, item) pair, or explicitly on
  `POST /api/v1/maintenance/printers/{printer_id}/items/{item_id}/complete` ("mark done"). Baselines
  default to `0`/`0` for job_count/job_time triggers (so a newly-added item reflects the printer's full
  lifetime wear, not a clock that silently starts at "whenever someone first checked"); `last_done_at`
  defaults to *now* (so a newly-added calendar trigger doesn't appear instantly overdue) — this asymmetry
  is intentional, see the comment at `maintenance_service.py::_get_or_init_state`.
- `printers.lifetime_job_count`/`lifetime_print_seconds` (see the `printers` entry above) are the only
  counters these baselines are diffed against; `mark_done` resets both baselines to the printer's current
  lifetime counters.

### api_keys
`id, name, key_prefix` (unique, indexed — first `PREFIX_LEN`=12 chars of the raw key, e.g. `thm_ab12cd34`,
unhashed, used for fast lookup before the hash compare), `key_hash` (sha256 hex of the full raw key),
`scopes: JSON[str]`, `enabled: bool, created_at, last_used_at?, revoked_at?, expires_at?`. A key past
`expires_at` is treated as invalid by `require_scope`'s resolution the same as `enabled=False`, without
needing an explicit revoke.
- The raw key itself is never stored — only `key_prefix` (for lookup) + `key_hash` (for verification).
  Shown to the user exactly once, in the `POST /api/v1/api-keys` response.
- `scopes` is a subset of the fixed `SCOPES` registry in `app/auth.py` (see `backend.md`'s Auth section).
- `customer_id` FK? — set only for customer login sessions (`POST /auth/login`, scopes `["customer"]`,
  30-day expiry). Hidden from `GET /api-keys`; revoked when the customer is disabled or its password
  changes.

### customers
`id, name, email?` (unique, stored lowercased; nullable since v099 — BIZ-423: a customer needs an email **or** a phone, and a
name **or** a company, enforced by the API; no email = can't sign in, and clearing it revokes their sessions), `password_hash` (PBKDF2 — `services/password.py`),
`enabled, created_at, phone?, company?, notes?` (contact fields, v023). Staff-managed via
`/api/v1/customers` (`customers:read`/`customers:write`); no self-signup. Password is optional on create —
without one `password_hash` is `""`, which login always rejects (exposed as `has_password: false`) until
staff set one.

### admin_account
Singleton (id=1), created by migration v022 on first boot: `username="admin", password_hash?`
(PBKDF2, NULL until set), `allow_local_login: bool=true` (keyless local-network access is admin),
`recovery_code_hash?, recovery_code_expires_at?, recovery_attempts` (log-delivered one-time code —
`services/admin_account.py`). `auth.get_admin_account()` creates the row if missing (test DBs).
`api_keys.admin_session` marks admin login sessions (hidden from `GET /api-keys`, revoked on
admin password change/recovery).

### bootstrap_sentinel
**Retired** (bootstrap hatch removed): no ORM model, never read or written by app code. The table is still
created by migration v015 (raw SQL, `id, created_at`) so migration history stays linear; fresh and existing
databases both carry an empty unused table. It used to be a concurrency guard for the old "bootstrap when
`api_keys` is empty" flow of `POST /api-keys`.

## Migrations

Indexes on the columns the queue, project, library and customer pages filter and join on are v109 (`v109_core_indexes.py`, not declared in
`models.py`), with a unique index on `lower(customers.email)` (plain, not unique, on an install that already holds two emails differing in case).

See `backend/app/migrations/` for versioned migration files. `runner.py` applies pending migrations
at startup — **not** `Base.metadata.create_all()`, which is never called in production (only in test
fixtures). To add a column or table:

1. Create `backend/app/migrations/v00N_your_name.py`:
   ```python
   version = N
   name = "your_name"
   async def up(conn):
       # new column: idempotent guard first
       cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(foo)"))).fetchall()}
       if "bar" not in cols:
           await conn.execute(text("ALTER TABLE foo ADD COLUMN bar TEXT"))
       # new table: CREATE TABLE IF NOT EXISTS ...
   async def down(conn): ...
   ```
2. Register it in `runner.py`: `from . import ..., v00N_your_name`; add to `_MIGRATIONS`.

CLI: `cd backend && python -m app.migrations.migrate up|down` (v001 imports `app.models` so `create_all` sees the tables on a fresh DB; `down` is only reliable for the newest migration — several older `down()`s can't run on SQLite).

## Frontend ↔ backend shape contracts

- Job API dicts emit both `order_id` (the linked order, if any) and `project_id` (the linked project,
  if any). These are independent nullable FKs on the jobs table.
- `ApiOrder.status: StatusKey`, `progress: number` (0..1, ×100 for the bar).
- `LoadedFilament` (frontend `api/printers.ts`) mirrors the slot dict; `filament_id` is Bambu AMS code or null (not Spoolman); `filament_profile?` and `spoolman_spool_id?` are optional.
- `loaded_filaments` reaches the Fleet UI via `fleet.py` merging the DB row over the live state.
- `low_stock_warning: {spool_id, spool_label, remaining_g, needed_g, message} | null` — on each job in
  `GET /api/v1/queue` and on each `printer_configs[]` entry in `GET /api/v1/jobs/{id}/details`. Built by
  `spool_check.check_spool_sufficiency`; `null` means either "sufficient" or "nothing to check yet"
  (no bound spool, Spoolman unreachable) — the frontend treats both the same, never as an error state.

None of these shapes are shared via codegen — every TS type mirroring a backend response is hand-kept
in sync. See `backend-review.md`/`frontend-review.md` §1 before changing a field on either side.


### installed_plugins, audit_log  (v039 — BIZ-223)

`installed_plugins{plugin_id PK, version, name, publisher, source upload|github, source_url, ref, subdir, commit_sha, archive_sha256, installed_at, status pending_restart|active|error|pending_removal, error, previous_version}`: one row per **non-bundled** plugin (bundled ones have none); the code lives in `<data>/plugins/<id>/<version>/` (+ a `.themis-installed.json` listing the migrations that version ships). `status` is written by the installer (`pending_*`) and by `plugins/loader.reconcile` after each start (`active`/`error`). `audit_log{id, at, actor, action, target, detail JSON}` is append-only: `plugin.install|upgrade|rollback|uninstall`, `system.restart`; the actor is `session:<key id>` or `local-admin`; rows commit in the same transaction as the change they describe.

### event_outbox, event_deliveries  (v045 — BIZ-249)

Durable event outbox (`docs/events.md`). `event_outbox`: `id`, `event_id` (unique, the envelope id), `dedup_key` (unique, nullable —
a second publication of the same logical event stores nothing), `name`, `schema_version`, `source`, `occurred_at`, `envelope`
(JSON), `created_at`; written in the publisher's own transaction. `event_deliveries`: one row per (outbox event, subscriber key
`core:<name>` | `plugin:<id>:<handler>`) — unique together; `status` `pending|delivered|dead`, `attempts` (committed before the
handler runs), `next_attempt_at` (backoff / dormant re-check), `last_error` (redacted), `last_attempt_at`, `delivered_at`. Index
`(status, next_attempt_at)`. Finished outbox rows are purged after 7 days.

### jobs.maintenance_accrued  (v046 — BIZ-269)

`jobs.maintenance_accrued BOOLEAN NOT NULL DEFAULT 0`: set to 1 by the `job_complete.maintenance` subscriber in the same transaction that
bumps `printers.lifetime_job_count` / `lifetime_print_seconds`, so a redelivered `job.complete` event cannot count a job twice. Jobs
already `complete` when v046 ran are backfilled to 1 (the old inline path counted them).

### projects.external_ref, idempotency_keys, webhook_destinations  (v047 — BIZ-172)

`projects.external_ref VARCHAR(255)` + partial unique index `ux_projects_source_external_ref (source_app, external_ref) WHERE external_ref IS NOT NULL`.
`idempotency_keys{id, scope, key, request_hash, state in_progress|done|partial, status_code, response JSON, created_at, claim_token (v084, GH #246)}` unique `(scope, key)`. `claim_token` names the request holding an in-progress claim (a stale takeover replaces it); `release` only frees the caller's own claim (`idempotency.new_owner()`); `complete` / `partial` apply while the key is in progress, whoever finishes first (committed work outranks a running claim).
v086 normalize_open_strings (data only, Y6): out-of-set `printer_alarms.severity` -> `normalize_severity` (synonyms mapped, unknown -> `fatal`), `projects`/`orders.order_type` -> `internal`, `maintenance_triggers.unit` -> `days` (calendar) / NULL (other trigger types), so the matching response fields are closed `Literal`s.
`webhook_destinations{id, name UNIQUE, url, secret, events JSON ([] = all), enabled, created_at, updated_at, last_attempt_at, last_success_at, last_status, last_error}`;
v047 copies a configured legacy `webhook_config` row (id 1) into the destination named `default` (the old table stays, unused).


Migration v066 (BIZ-366 v2) makes inventory per print attempt: `job_spool_snapshots.attempt_id` (NOT NULL, `''` for older rows; unique key (job_id, attempt_id, provider, spool_ref), table rebuilt) and nullable `inventory_pending_writes.attempt_id`. Job details: `filament_usage_context` (core, per attempt), `filament_usage_report` (the printer plugin's v2 report), `filament_accounting` (core: `{attempts: {attempt_id: {result, source, grams, slots, uses, notes, provider}}, total_grams}`).

Migration v065 adds nullable JSON `jobs.unmatched_filaments`: a map from printer id to unmatched model filament numbers, captured with a fleet-wide filament block. `NULL` means no stored filament failure; the details API returns `{}`. Requeue, unblock and a successful claim clear this snapshot.
