# BIZ-392 follow-up: file links name the 3MF part

Owner reply (2026-12-14): "The link needs to denote which plate or object of a given 3mf (this is the link to parts
intent). This is not an issue when linking to STLs."

## Design
- `file_links` gains `target_kind` (`file` | `3mf_plate` | `3mf_object`, same vocabulary as project items) and `target_ref`
  (plate number / object id, `''` for a whole file) plus `target_label` (display: "Plate 2" / the object's name). Unique on
  (sliced file, model file, kind, ref), so one G-code can link several parts of one 3MF.
- Rules (`file_links.set_links`):
  - an STL (any non-3MF model) links as `file` only;
  - a `.3mf` model must name a plate (one it has) or an object (an id the project builder lists, when one is configured);
  - an existing whole-file link to a 3MF (made before this change) is kept as long as it is re-sent unchanged, and is shown
    as needing a part.
- `PUT /files/{id}/links` body: `links: [{model_file_id, target_kind?, target_ref?}]` (replaces `model_file_ids`).
- Read: each `prints` / `printed_by` entry carries `target_kind`, `target_ref`, `target_label`. A model's
  `completed_jobs` counts each linked file once, however many of its parts it links.
- UI (`FileLinksCard`): linking a 3MF (suggestion or picker) asks for the plate or object first; rows show the part; a legacy
  whole-file 3MF link is flagged "pick a plate or object (unlink and link again)".
- Migration v098 rebuilds the table (SQLite cannot drop the old unique constraint); existing rows become `file`.

## Tests
Backend: STL link stays whole-file; 3MF without a part → 422; plate out of range → 422; unknown object → 422; object label
resolved from the builder; two parts of one 3MF; legacy whole-file 3MF link survives a re-send; model total counts a file once;
migration keeps rows. Frontend: 3MF link asks for a part and sends it; rows show the part; legacy flag.
