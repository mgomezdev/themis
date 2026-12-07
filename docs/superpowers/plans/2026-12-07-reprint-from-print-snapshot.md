# Reprint a project from what it printed with

**Goal:** reprint an old customer project weeks later with the same files, settings, printer type and filament, as a new
`planning` project that goes through the normal Builder → promote → queue path.

## Design

- **Snapshot at print start.** `mark_printing` writes job detail `print_snapshot` (origin `core`) in the same commit as
  `status=printing`: printer id/name, `model_uuid`, the resolved process profile, job and config overrides, and the filament tuple
  of each slot in the job's slot plan (`services/print_snapshot.build`). No migration: `job_details` holds JSON.
- **Per-item filament.** `print_snapshot.item_filament`: the one printed filament that satisfies the item's own ask (same
  filament in two slots counts once). Ambiguous or no match ⇒ the item's own ask.
- **Source job.** Latest completed job carrying the item that has a snapshot, else the latest job that reached a printer.
- **Reprint** (`services/reprint.py`, `GET`/`POST /projects/{id}/reprint`): copies picked items (picked quantities) and their
  groups (same copy rules as `held_projects`); asks prefilled; a group's targets become `model:<uuid>` + printed profile when every
  picked item of the group has a snapshot and they agree, else the group's own targets. Source project only read.
- **UI** (`ReprintDialog`): tick parts, set quantities, see the printed filament/printer/profile and whether it came from a print
  record; create → Builder of the new project.

## Out of scope

Direct (non-project) jobs, combining several projects in one reprint, reusing old gcode, auto-queueing.

## Tests

`tests/services/test_print_snapshot.py`, `tests/api/test_project_reprint.py` (planted case: source edited after printing; control:
never-printed project; old jobs without a snapshot; subset leaves source byte-identical; bad picks create nothing),
`frontend/src/components/ReprintDialog.test.tsx`.
