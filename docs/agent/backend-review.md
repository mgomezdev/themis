# Backend Review Guide

Checklist for reviewing a backend change (or the backend half of a cross-cutting one) before it's
considered done. Read `backend.md`, `data-model.md`, and `conventions.md` first if you haven't — this
doc assumes that context and doesn't repeat it. These are systemic gotchas specific to this codebase's
shape, not generic advice.

## 1. Filament identity — know which ID space you're in

This codebase has more "filament identifiers" than it looks like at first, and they are not
interchangeable:

- `job_printer_configs.filament_id`, `material_provider`, `material_ref` — legacy columns, **no longer read or written** (a job's ask
  is the tuple below and never references a material).
- `printer.loaded_filaments[slot].spoolman_spool_id` — a Spoolman **spool** (physical instance) ID.
  Not the same thing as the above, despite the similar name.
- `job_printer_configs.ask_manufacturer/ask_type/ask_subtype/ask_color` — the eligibility **ask** (a tuple; NULL = undefined, subtype
  `any` = wildcard), matched against a printer's loaded slots (`services/filament_matching.py`). The legacy `filament_type`/`filament_color`
  columns hold `"any"` strings and are history only. Not what actually gets used for slicing.
- `filament_profile` (on a config, or a loaded slot) — the **OrcaSlicer preset name**, a string, used
  for slicing. Legacy fallback on the config; the real source is the matched slot's own value.
- `printer.loaded_filaments[slot].filament_id` — for Bambu, this is the **AMS tray code**, not a
  Spoolman ID at all.
- `tool_index` vs `filament_map` — two different addressing schemes for multi-material jobs (single
  tool selection vs. a per-model-filament→tool mapping list). Don't assume one implies the other.

Before writing code that reads or compares any of these, confirm which one you actually have. Before
reviewing code that touches filament matching, spool binding, or multi-material routing, confirm the
author didn't conflate two of the above.

## 2. Contract fidelity with the frontend

API response types flow to the frontend by codegen: route `response_model` -> `openapi.json` -> `npm run gen:api` in
`frontend/` -> `src/api/schema.gen.ts` (a test fails while it is stale), so a renamed/dropped response field fails the FE's
`tsc -b`. A field a model leaves free-form (`JsonValue`/`JsonObject`) is hand-narrowed on the FE with `Refine`, so type it in the
model when you can. Still hand-synced: the `SCOPES` registry mirrored in `frontend/src/api/apiKeys.ts`, `Sidebar.tsx`'s settings
nav. `/ws` frames are generated too (`api/schemas/ws.py` -> `openapi.json` -> `WsMessage`, read through `parseWsMessage`); a new event needs
a model there and an `EVENT_SCOPE_MAP` entry (`tests/test_ws_messages.py` fails otherwise). `frontend/src/api/contract.test.ts` checks every FE URL/method against `openapi.json`.

If a change adds or renames a response field the frontend consumes, grep the frontend for where it's
read and confirm the key matches byte-for-byte — don't trust a plan, a negotiated contract, or "I
already checked this." Same in reverse for a new required frontend-side field. If you touch
`app/auth.py`'s `SCOPES` or add a Settings sub-page, check the two known hand-mirrored spots
(`api/apiKeys.ts`, `Sidebar.tsx`'s `settingsSubItems`) for drift.

## 3. Async / queue-loop safety

`queue_engine.py`'s `_process_queue` loop reconciles running jobs before claiming new ones each
iteration. Anything awaited synchronously on that path — including several calls deep — adds its
latency to every iteration. Real external I/O (HTTP, SMTP, printer control calls) must not be awaited
directly there.

The established pattern for this is `webhook_service.schedule()`: do the fast synchronous part (load
config, build payload), then hand the actual delivery to `asyncio.create_task(...)` instead of
awaiting it. Any new fire-and-forget delivery mechanism should follow the same shape.

## 4. Session & DI discipline

Every DB read/write in a request handler goes through `Depends(get_session)` — never a raw import of
`SessionLocal`/`engine` from `database.py`. Code that imports the module-level session factory
directly bypasses the test suite's per-test-DB override and silently depends on whatever's actually in
`<repo-root>/data/themis.db`. `printer_manager` (via `set_session_factory()`) takes an injectable session factory
instead of a direct `SessionLocal` import. Its factory defaults to `None` and is only set to the real `SessionLocal` in `app/main.py`'s lifespan, which
the test client's `ASGITransport` never runs, so it stays `None` under test and its factory-gated
methods (`if not self._session_factory: return`) just no-op rather than touching any DB — harmless, but
means printer_manager's own DB-dependent behavior isn't exercised by the shared `client` fixture; tests
that need it call `mgr.set_session_factory(...)` themselves (see `test_ams_merge.py`). Don't reintroduce
a direct `SessionLocal` import in new background/singleton code; follow the `set_session_factory()`
pattern instead.

## 5. Migrations

New table → fine to ride on `Base.metadata.create_all`. New column on an *existing* table → needs its
own migration file (`backend/app/migrations/v0NN_name.py`, registered in `runner.py`) — there is no
other mechanism. See `data-model.md` § Migrations for the exact steps. If the table/column belongs to a
migration that hasn't shipped anywhere yet (still in an unreleased branch), amend it in place instead
of adding a new one for a field that should've been there from the start.

Pydantic's plain `BaseModel` silently drops unknown fields on write, with no error — so a field the
frontend sends but that has no matching column, and no line in the route assigning it, disappears
without a trace instead of failing loudly. When reviewing a new field on a request/response model,
confirm it has a matching column *and* that the route actually assigns it in both directions.

## 6. Query efficiency on polled endpoints

`/api/v1/queue` and `/api/v1/fleet` are polled frequently by the frontend. A per-row `session.get(...)`
or `session.execute(select(...))` inside a loop over jobs/configs/printers on either of these routes is
worth batching (`select(Model).where(Model.id.in_(ids))`, build a dict, look up from that) rather than
leaving as N+1 — the cost compounds with poll frequency in a way it doesn't on a one-shot endpoint.

## 7. Secrets

Convention: a secret field never round-trips in a GET/PUT response. The `*ConfigOut` schema exposes
`has_<field>: bool` instead (e.g. `WebhookConfigOut.has_secret`, `SpoolmanConfigOut.has_api_key`); the
`*ConfigIn` schema still accepts the real value for writes, with the existing omit/empty/value semantics
(omit = leave unchanged, `""` = clear, non-empty = set). A route that needs the real value internally
(sending the webhook, calling Spoolman) reads it straight off the ORM row — never through the `Out`
schema. If a caller needs to reuse the *saved* secret without re-entering it (e.g. `/spoolman/test`),
have it omit the field and let the route fall back to the row's value, rather than trying to round-trip
a masked placeholder. Apply this to any new secret field.

A URL that embeds a secret (webhook destinations) is returned masked (`webhook_service.mask_url`: userinfo, query values and token-like path segments -> `***`). On write, an echo of the masked read (or an omitted `url`) keeps the stored URL, `""` clears it, and any other value containing `***` is a `422` (`check_url_write`) - never store a literal mask. The frontend omits `url` unless the field was edited.

## 8. Existing invariants

Don't violate anything in `conventions.md` § Invariants (blocked vs failed, `awaiting_plate_clear`,
`filament_profile` vs the ask, per-printer flags read from the client not `StartPrintOptions`,
cancel↔stop, head-of-line queue, mandatory auth scopes). Re-read the relevant invariant before writing
code that touches one of these areas, not just before review.

## 9. Tests

The test suite is part of the diff under review, including a test-only one. A green run is necessary, not
sufficient — check that each test could fail:

- **Falsifiable.** TDD: a test that failed for the right reason before the fix, for every behavior change. If
  the diff doesn't show it, mutate the changed line (flip a condition, drop an assignment) and confirm a test
  goes red; a test that survives is not a test. Assert state (re-read the row / response body), not just a
  status code or "didn't raise".
- **DB.** Use the shared `session_factory` (`tests/conftest.py`): a per-test SQLite *file* with the app's
  production pragmas (FKs on, a connection per session). Flag `sqlite+aiosqlite:///:memory:` (one shared
  connection, no FKs) and any orphan row — seed the parents with `create_printer` / `create_job` /
  `upload_3mf` / `make_3mf`. Wait with `tests/waiting.py:wait_until`, never `sleep`.
- **Isolation.** No real network, vendor connects, or `<repo-root>/data/themis.db`; the `printer_manager`
  singleton is reset between API tests. Test data with unstable bytes (zip timestamps) makes hash-based
  assertions flaky — `make_3mf_bytes` fixes them.
- **Contracts.** A renamed/added response field, changed route or param → regenerate `openapi.json`
  (`python scripts/export_openapi.py` from the repo root; CI diffs it) then `npm run gen:api` in `frontend/` and fix the
  `tsc -b` errors. Routes without a `response_model` (the allowlist) are protected only by a hand grep of both sides — do it. `/ws` frames
  are models (`api/schemas/ws.py`): a changed payload updates its model, then the same regeneration; a drifting producer is only logged at
  runtime (the frame is sent unchanged), so `tests/test_ws_messages.py` is the guard.
- **Ratchets.** `fail_under` in `pyproject.toml` only goes up. A diff that lowers it, adds `# pragma: no
  cover`, skips/xfails a test, or deletes one without a replacement needs a stated reason in the PR.
- **Run it.** Author: full suite green (`pytest -ra -n auto --cov` from `backend/`, as CI does) and `ruff check .` clean before calling
  anything done — that is what the marker's `checks` attests. Reviewer: don't re-run everything; run the
  tests you're judging, and mutate the code they cover to see them go red.

## 10. Public (unauthenticated) routes

`app/api/routes/public.py` is the one deliberate exception (besides the login/recovery routes in
`session.py`) to § 4's "every route requires `Depends(require_scope(...))`" rule — its single route,
`GET /api/v1/public/projects/{token}`, is addressed by an unguessable per-project token instead. This is
intentional, not an oversight: don't add `require_scope` to it, and don't add a second route to that
file without re-reading its module docstring first. If you're reviewing a change near this file, the
question isn't "does this have auth" (it deliberately doesn't) but "does the response leak anything
beyond what `docs/agent/data-model.md`'s § projects documents as the intended public field list."

## 11. Isolated slice directories

Three separate slice output directories exist under the data dir, and none may ever write into
another's: `gcode/<job_id>` (production — a live upload/print may be reading from this), `gcode_verify/
<job_id>` (`verify-slice`, debug-only), `gcode_manual_complete/<job_id>` (`complete-manually`). Both
non-production paths exist specifically so a debug/manual slice action can safely run even while a job
is genuinely `printing`/`uploading` through the production path. If you add another slice-invoking
route, give it its own isolated subdirectory rather than reusing one of these.

## 12. Provider boundary (Laminus / Spoolman)

Core code reaches Laminus and Spoolman only through `SlicingProvider` / `FilamentInventoryProvider`
(`app/services/providers/`, `docs/provider-interfaces.md`); `tests/test_provider_boundary.py` fails on a
core import of an adapter-internal module, a vendor symbol, or a new `httpx` importer. When reviewing:
- A new call to the sidecar or Spoolman = a new method on the ABC (+ fake + contract-suite case + adapter),
  not an `httpx` call in a route/service. A new capability a provider might lack = a flag, and the call
  site checks it (skip, don't error).
- **Sync vs async.** Slicing-provider methods block (poll ≤ ~620 s): only from the queue thread pool,
  `asyncio.to_thread`, or `run_in_executor` — never on the event loop. Inventory methods are awaited.
- **Legacy shapes.** Routes that return vendor JSON use the DTO's `raw` (`[f.raw for f in …]`) so
  `openapi.json` doesn't move. Persisted ids stay opaque strings/ints as stored.
- **Format knowledge** (gcode estimates, override inspection, curated settings + labels) goes through
  `get_format_provider()` (offline `FormatProvider`, returns frozen DTOs; the route serializes them) — it works with no
  server configured; `get_slicing_provider()` returns `None` then. `compatible_presets` needs a catalog: it stays on `SlicingProvider`.
- Tests patch the accessor in the module under test with a `tests/fake_providers.py` fake; assert resulting
  state (re-read the bindings / the job's estimate), not just that a mock was called.
