# Save the 3D view as an STL's thumbnail (BIZ-445)

Ask: take the current view of an STL render and save it as the thumbnail. Always replaces the existing one, no history.

- API: `POST /files/{id}/thumbnail` (multipart PNG, `files:write`), STL only, returns the `LibraryFileOut`. No migration: the
  key goes in `plates[0].thumbnail_path`, where every thumbnail reader already looks (library, queue, job, sliced versions).
- Name `view-<sha256[:12]>.png`: a new picture is a new URL, so no browser shows the old one. Others under `<id>/thumbnails` are deleted.
- `LibraryScanner.refresh` / `lost_files.repair` re-parse a file, and an STL parses to "no thumbnail": keep the saved view while the
  bytes are the same; drop it when they changed (it shows another model).
- `stlScene.mountStlScene` returns `{ dispose, snapshot }`; `snapshot` redraws the current camera at 512 px (long side), transparent.
- `StlViewer`: "Use view as thumbnail" button under the model, so it is on both the library details and the project page.
