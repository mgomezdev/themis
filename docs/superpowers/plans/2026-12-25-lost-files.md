# Lost library files: flag, review, repair

**Asked (2026-12-25):** a file that vanishes is flagged lost, never removed. A place to review lost items and remove or repair each.
Repair points the entry at another file and keeps its history, tags and links. Checksums to catch moves and duplicates.

## What was there
- sha256 per library file (`uploaded_files.content_hash`), read again only when size or mtime changed.
- A scan matched a move by checksum, but only against rows still there, and one row per checksum.
- A scan **deleted** the row of a vanished file unless a job, project or part used it: its tags, sliced-version links and file links went too.

## Decisions
1. A scan never deletes. No file and no match ⇒ `missing`. `RescanOut.removed` goes; `missing` = how many are lost now.
2. Checksum match looks at every entry without a file, lost in this scan or long ago; also when the bytes are uploaded to another folder.
   Preference: not removed by a person, same name, oldest. The entry takes the file's new name.
3. New `uploaded_files.removed` (v106): a person removed the file and only job history needs the row. Hidden from the library, never "lost".
   Its tags and part links go, as they do with a deleted row. Rows from before v106 can't be told apart: they show as lost once.
4. `GET /files/lost`: entry + what uses it + suggestions (`same_content`, then `same_name`).
   `POST /files/{id}/repair {file_id}`: the lost entry keeps its id and takes over the target's path and bytes; everything that hung on the
   target's row is moved to it and that row goes. Nothing is dropped silently: two different parts on one file ⇒ 409.
   Different kind (STL/3MF/G-code) ⇒ 422. Target in a running job ⇒ 409.
   Different bytes ⇒ as an edit in place: sliced versions read "source changed", G-code printers are the target's, unfinished jobs confirm again.
5. Remove = the existing `DELETE /files/{id}` (active job or project ⇒ 409 with the reason).
6. `GET /files/duplicates`: same checksum at several paths. Report only: copies can be on purpose.
7. UI: Files gets a tab "Lost & duplicates (n)" and a notice in Library while n > 0; cards and rows say "Lost"; the detail panel offers Repair.
   Repair dialog: suggestions, search in the library, or upload the file (goes to the entry's folder, then repair).

## After the review
- Remove on a lost entry never deletes a file: when the entry's bytes are back (a drive that was away), 409, and it is no longer lost.
- Repair checks both rows again once nobody else can write, and refuses with 409 if either changed while the file was read.
- One file under two names (disk that ignores case, link) is one file: a case-only rename moves the entry, and it is no duplicate.
- Checksum before path, also on upload; empty files match nothing; one unreadable file does not stop a scan.
- A deleted G-code stays in a model's "printed by" (its prints count), marked as deleted.

## Not done
- No timed scan: runs at startup and on Rescan. A move and an edit at once can't be matched by checksum: that is what Repair is for.

## Tests
Scanner (flag, later match, duplicates, name, removed), repair (every foreign key to `uploaded_files` is handled, checked against the
metadata), routes, migration, screens, mocked e2e on phone and desktop.
