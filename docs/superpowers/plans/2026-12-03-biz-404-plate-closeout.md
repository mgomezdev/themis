# BIZ-404 — Plate closeout on a plate map

Linear: BIZ-404. Branch: `feature/biz-404-plate-closeout`. Builds on BIZ-405 (plate map view + `plate_map.render_snapshot_svg`),
BIZ-407 (Laminus emits unique per-object labels + footprints in every artifact), BIZ-364 (print results), BIZ-365 (waivers).

## Scope brief (themis-planning)

- **Change shape:** cross-cutting — provider format parsing, 2 new JSON columns on `jobs`, 1 on `gcode_files`, 1 int column on
  `job_item_failures` (migration v085), print-results service, plate-clear / job-results routes + 2 new job routes, the
  Print results dialog (Fleet + History), job detail + failure log snapshot links.
- **Invariants in play:** vendor/provider boundary (core never parses Orca G-code: the provider's offline `FormatProvider`
  does, returning a neutral DTO); queue loop never blocks (geometry parsed in `asyncio.to_thread`); every finished project plate
  gets a result (unchanged: `apply_clear_defaults` still covers unreported plates); assumed failures never count toward
  waivers (unchanged); auth on every new route; response models + `openapi.json` + `gen:api`.
- **Boundary (from the issue):** no stored or inferred object → part mapping. Geometry is labels + footprints only. The only
  object → part link is what a person picks at closeout, stored as that job's closeout record.
- **Doc drift found:** `docs/agent/linear-sync.md` names a "Develop" status; the team's status is now "In-progress".

## Decisions

1. **Where geometry comes from:** the sliced artifact itself, through `FormatProvider.parse_plate_objects(path, plate)` →
   neutral `PlateObjects(bed, objects[label, polygon])`. Laminus's format provider reads what BIZ-407 guarantees is in every
   artifact: `EXCLUDE_OBJECT_DEFINE NAME= POLYGON=` (Klipper) or `M486 A` + extrusion extents (Marlin) in the G-code, the
   `.gcode.3mf` plate G-code (falling back to `Metadata/plate_N.json` `bbox_objects`), and `printable_area` for the bed.
   Chosen over reading Laminus's `GET /jobs/{id}` `objects` because the artifact path also covers slice-cache hits and
   uploaded pre-sliced files, and needs no `SlicingProvider.slice` contract change. Fallback bed: none (review decision): with no `printable_area` the dialog gets `bed: null` and draws objects without a bed; a printer's configured bed size need not match the slicer's printable area.
2. **Storage:** `gcode_files.plate_objects` at slice/stage time (parsed in a worker thread); copied to `jobs.plate_objects`
   in `mark_printing` (the artifact the printer actually printed). `jobs.skipped_objects` (list of labels, written by BIZ-396
   later; read here). `jobs.plate_closeout` = `{"objects": {label: {"state", "project_item_id", "skipped"}}, "whole_plate_failed",
   "snapshot": bool, "at"}`: the per-object states kept as data for later analysis.
3. **States:** green = succeeded (implicit, never sent), red = `failed`, yellow = `not_printed`.
   Part results: failed = red picks, not printed = yellow picks, succeeded = on-plate − both. Yellow parts are requeued
   (`requeue_pending`) but recorded in `job_item_failures.quantity_not_printed`, which nothing counts as a failure: the retry
   limit, waivers and the failure log all filter on `quantity_failed > 0`.
4. **API:** `PlateResults` / `JobResultsBody` gain `objects: [{label, state, project_item_id?}]` and `whole_plate_failed`.
   With `objects` (or `whole_plate_failed`), the server derives per-part counts; the legacy `results` counts stay for API
   callers (the UI no longer sends them). Validation (422): unknown label; red/yellow without a part on a project job (unless
   whole plate failed); part not on the plate; more of a part marked than the plate held.
   `GET /printers/{id}/plate-results` gains `objects`, `bed`, `project_job`; it also offers the printer's latest finished
   **non-project** job when it has geometry and no closeout (marks only, no parts, no counts).
   New: `GET /jobs/{id}/plate-results` (same shape, for History's late report) and `GET /jobs/{id}/closeout/snapshot`
   (`image/svg+xml`, `jobs:read`, CSP `default-src 'none'`).
5. **Snapshot:** when at least one object is red (incl. whole plate failed), `plate_map.render_snapshot_svg` renders the
   stored geometry with the three states; written to `LocalDiskArtifactStore(<data>/closeout)` key `jobs/<id>/closeout.svg`
   (overwrite on a correction; deleted when a correction has no red). No geometry → no image. Linked from the job detail
   (`closeout`) and from each failure-log row (`snapshot`).
6. **UI:** `PrintResultsModal` replaces the count inputs with `PlateMap`: every object starts green (skipped ones red);
   clicking selects it; Succeeded / Failed / Did not print + a part picker (project jobs) set it; "Whole plate succeeded"
   resets, "Whole plate failed" marks all red with no picks (an edit after that leaves whole-plate mode). No geometry and no
   objects: only the two whole-plate buttons. Submit is disabled with a reason while a pick is missing or over-counted.

## Tasks

1. Format provider: `PlateObjects` DTO, `parse_plate_objects` (Laminus impl + base default `None`), tests on real-shaped
   G-code / `.gcode.3mf` fixtures (Klipper polygon, Marlin M486 extents, 3MF json fallback, no labels → None, bed parse).
2. Migration v085 + models; mutation-checked migration test.
3. Slicing/staging stores `plate_objects`; `mark_printing` copies to the job; tests via the queue fixtures.
4. `print_results`: `closeout_counts(job, objects, whole_plate_failed)`, `record_and_restore(..., not_printed=)`, the
   correction path subtracts not-printed too, snapshot write/delete; tests: counts, validation, yellow requeues without
   holding/waiving, retry limit unaffected by yellow, snapshot only with red.
5. Routes + schemas; `openapi.json`; tests for each route incl. non-project closeout and the snapshot route.
6. Frontend: modal rewrite, History late report via `GET /jobs/{id}/plate-results`, job detail + failure log links; tests.
7. Docs: `docs/agent/backend.md`, `frontend.md`, `data-model.md`, `docs/laminus-api-for-agents.md` note (Themis reads the
   labels/geometry from the artifact), linear-sync drift.
