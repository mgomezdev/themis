# Fixes from the third-party review

A third party reviewed `a7d33db1`. Each finding was checked against `develop` (529f7680) and the confirmed ones are fixed here.

## Decisions

- **Printer credentials never leave in an API answer.** They are left out, not blanked, and `secrets_set` names the saved ones. A client that
  sends back what it read therefore keeps them; `""` clears one. Testing a saved printer with its saved credentials needs `printers:write`.
- **Commit first, then wake or delete.** The queue is woken and files are deleted only after the commit that makes it right to.
- **Client state is replaced, never changed in place**, so a reader on another thread sees a whole state (Bambu, Moonraker, Snapmaker).
- **No database write is held open** while a file is parsed, hashed or sliced. A library scan saves file by file.
- **Migration v109 only adds indexes.** Customer email is unique without case; an install that already holds such a pair gets a plain index.
- **Limits**: a fleet import is at most 5 MB, a restore is refused when it can't fit the free disk, job history returns at most 1000 rows.
- **One `/ws` per browser tab**, one poll per status, one read of the queue settings. A live frame that lands while a list is being read is
  applied again over the answer.
- **Another row is a fresh screen** (`ById` in `App.tsx`), instead of a guard in each of the detail screens.

## Checked and left as it is

- The plate gate is set in memory before the commit on purpose: if the commit fails, the printer waits for a person rather than starting.
- `_availability_pass` claims with conditional UPDATEs; a start lock there would only stall the queue.
- Bulk file moves stay one at a time: two files of one name moving into a folder together could both find the name free.
- Timestamps keep their stored formats: a new format beside the old rows would sort wrongly.
- Stores that copy in place during a restore, `flush_lock` across HTTP, and `call_for` on a worker thread are documented designs.
- Splitting the large files and replacing the remaining browser `confirm`/`alert` boxes (already capped by `uiRatchet.test.ts`) are separate work.
