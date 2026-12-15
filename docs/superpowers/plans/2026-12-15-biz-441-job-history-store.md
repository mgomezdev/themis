# BIZ-441 — Job history store

**Goal:** everything Themis (or a plugin) creates for a job lives in a Themis-owned, write-once, hash-checked store under the
data dir; source material stays in the library. Every model job's slice is saved there and stays reusable by the slice cache.

## Design (as built)

- **Store:** `<data>/job-history/` (`config.get_job_history_dir`). Keys with the reserved prefix `job-history:/` route there
  through `LibraryStore` (`get_library_store()`), so the existing `uploaded_files` rows, FKs, thumbnails and eligibility code
  keep working unchanged. Library views, scans and upload dedupe exclude these rows (`UploadedFile.in_history()`).
- **Write once:** the history store is never handed `overwrite`; moves across library/history are refused; names are made
  unique (`put_unique` / `put_file_unique`). Closeout snapshots append `<n>.svg`.
- **Integrity:** sha256 at save; verified on cached-slice staging (`HistoryFileDamaged`), pack reuse (`job_history.check`),
  closeout read (`SnapshotDamaged` ⇒ 409) and rescans (`refresh_content_hash` flags, never re-hashes). New column
  `uploaded_files.damaged` (v101); damaged files are never reused.
- **Always save:** `QueueEngine.save_slice` is awaited after every fresh slice of a non-pre-sliced job, before upload, so the
  print record links it. A failed save warns (`slice_cache_info.save.outcome = failed`) and the print proceeds.
- **API:** `JobCreate.save_slice` and the generate body's `save_slice` removed; `save_slice_name` kept. `PATCH /save-slice`
  retries a failed save. Frontend: checkbox removed, name field kept, status + warning + retry in `SaveSliceControl`.
- **Plugins:** `PluginContext.job_history = JobHistoryWriter(plugin_id)` → `jobs/<id>/plugins/<plugin_id>/`.
- **Migration:** `job_history.migrate_legacy` at startup (before the scan): `Job Pack 3MFs/*`, files of `sliced_versions`,
  `<data>/closeout/jobs/<id>/closeout.svg`. Copy → verify → repoint → commit → delete; idempotent; edited files stay.

## Accepted edge cases

- Unindexed stray files under a legacy `Job Pack 3MFs` folder stay in the library (not Themis-indexed, so not provably ours).
- The production slice is still staged under `<data>/gcode/<job_id>/` for upload and removed at finish; the saved copy is
  the history record.

## Tests

`tests/services/test_job_history.py` (routing, write once, isolation, damaged flagging, plugin accessor, migration),
`test_slice_reuse.py` (history slice reused; tampered one refused, flagged, resliced), `test_slice_save.py`,
`test_slice_cache_api.py`, `test_plate_closeout.py`, pack tests; frontend `SliceCache.test.tsx`,
`NewJobScreen.cache.test.tsx`, `JobDetailScreen.test.tsx`, `ProjectDetailScreen.flow.test.tsx`.
