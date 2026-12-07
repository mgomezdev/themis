# Reprint a project from what it printed with

**Goal:** reprint an old customer project weeks later with the same files, settings, printer type and filament, as a new
`planning` project that goes through the normal Builder → promote → queue path.

## Design

- **Snapshot at print start.** `mark_printing` writes job detail `print_snapshot` (origin `core`) in the same commit as
  `status=printing`: printer id/name, `model_uuid`, the resolved process profile, job and config overrides, filament map and
  profile, the filament tuple of each slot in the job's slot plan, and each carried item's ask at print time
  (`services/print_snapshot.capture`; never blocks the start). No migration: `job_details` holds JSON.
- **Per-item filament.** `print_snapshot.item_filament`: the plate's one filament, or on a multi-filament plate the one the
  item's print-time ask singles out (same filament in two slots counts once). None singled out ⇒ the item's own ask,
  `source: no_match`.
- **Source job.** Latest completed job carrying the item that has a snapshot, else the latest job that reached a printer.
- **Reprint** (`services/reprint.py`, `GET`/`POST /projects/{id}/reprint`): copies picked items (picked quantities) and their
  groups (same copy rules as `held_projects`); asks prefilled; a group's targets become `model:<uuid>` + printed profile, overrides, filament profile and the colour map made exact (each colour asks for its printed tuple, no slot pins) when every
  picked item of the group has a snapshot and they agree, else the group's own targets. Source project only read.
- **UI** (`ReprintDialog`): tick parts, set quantities, see the printed filament/printer/profile and whether it came from a print
  record; create → Builder of the new project.

## Out of scope

Direct (non-project) jobs, combining several projects in one reprint, reusing old gcode, auto-queueing.

## Tests

`tests/services/test_print_snapshot.py`, `tests/api/test_project_reprint.py` (planted case: source edited after printing; control:
never-printed project; old jobs without a snapshot; subset leaves source byte-identical; bad picks create nothing),
`frontend/src/components/ReprintDialog.test.tsx`.
