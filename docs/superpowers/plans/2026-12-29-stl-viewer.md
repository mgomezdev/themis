# STL viewer (library + project page)

Ask: rotate/zoom STL previews in the library; see STLs from project details (preview pane; MVP = link to library).
Frontend only. No API/DB change (`GET /files/{id}/download`). New dep: three.js (approved), lazy chunk.

- `components/stlScene.ts`: three scene (STLLoader, OrbitControls, Z-up, render on change only, dispose).
- `components/StlViewer.tsx`: download + dynamic import of the scene; loading / error states.
- `FileDetailPanel`: STL files show the viewer instead of the empty placeholder.
- `ProjectDetailScreen` parts: file name links to `/files?file=id`; STL rows get a "3D" toggle, one preview open at a time.
- No list thumbnails (later, only if missed).
