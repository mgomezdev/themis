# Conventions & Gotchas

Non-obvious invariants and dev-environment traps. **Skim before editing or running anything.**

## Invariants (don't violate these)

- **Printer assignment after start**: once a print has started (`printing`), only a user action (cancel, requeue/edit, stop or delete the printer) clears `jobs.assigned_printer_id`; printers, plugins and the queue never release it (a print the printer ended in failure becomes `failed` and keeps the printer, without reserving it). Before the start (slicing/`sliced`/`uploading`) the queue still releases and rescues as before. Exception: a printer declared dead releases its job.
- **blocked vs failed**: `blocked` is *transient* — the queue re-evaluates it every cycle (filament
  mismatch, or a slice failure: `_handle_slice_failure` marks that printer's config `slice_failed` and blocks
  the job, even when every config has failed — it then waits for an unblock). `failed` is *terminal* — set
  only by an upload/start error after slicing (`_fail_job_post_slice`), never by a slice failure. Never set
  `failed` for a recoverable filament/slice issue.
- **awaiting_plate_clear**. Themis commits the reservation before sending a start command. An unconfirmed start
  keeps it reserved across restarts. The operator inspects the plate and clears it via `POST /printers/{id}/plate-cleared`
  (Fleet's "Ready for new work" button). Direct upload-and-print also reserves immediately before start, after uploading.
  Keep the database and `PrinterManager` in sync. The queue also requires `configured`,
  live idle status, and `queue_on`. If eligibility changes during upload, the queue retains the slice for a later attempt.
- **Versioned migrations, not `create_all` alone**: `init_db()` runs `Base.metadata.create_all` *then*
  `runner.py`'s Flyway-style migration runner (`backend/app/migrations/v00N_*.py`, applied in order,
  tracked in a `schema_migrations` table). A new table can ride on `create_all`, but a new column on an
  *existing* table needs its own migration file (see `data-model.md` § Migrations) — there is no
  `_migrate()` guard function; that pattern was retired.
- **Pre-sliced jobs (BIZ-188, BIZ-190)**: a job whose `UploadedFile` is a `.gcode` or a `.gcode.3mf` sliced archive
  (`library_scanner.is_presliced_file`; `file_kind()` checks `.gcode.3mf` *before* `.3mf` — same suffix) is never sliced. The claim skips slicing-provider resolution (`resolve_slicing`) entirely; `_run_slice_and_print` stages a *copy* into
  `<data>/gcode/<job_id>/` (`_stage_gcode`) and goes straight to upload+print — finished jobs delete their
  `GcodeFile` path, so it must never be the library's own file. `print_profile` is `""`, overrides are dropped on
  create/PATCH, the estimate is parsed from the header at create (no background test-slice) and `verify-slice` 422s.
  A missing library file blocks (not fails) the job. Themis can't verify gcode against a printer: the UI warns
  (`GcodeWarning`, dismissal remembered in localStorage) and the user owns the match — a job still needs explicit
  printers or a make/model target (BIZ-187). Vendors that only ingest a sliced archive set
  `raw_gcode_supported = False` (Bambu — raw-gcode start unverified); a `.gcode.3mf` needs `sliced_archive_supported = True`
  (Bambu only). `model_targets.accepts_file(printer_type, filename)` is the one check: a job on a file a printer can't
  take is 422'd for that explicit printer/model and never materialized onto it, and a config that slipped through
  blocks (never fails) at claim. A staged copy, and `LibraryScanner.unique_path`'s "name (2)" collision rename, keep the
  full `.gcode.3mf` suffix. A job on an archive must name a plate the archive has (422 otherwise).
- **filament_profile vs filament ask**: `job_printer_configs.ask_*` (manufacturer/type/subtype/color) is the *ask* (matched
  for eligibility; undefined = NULL, never the string `"any"`; `ask_subtype="any"` is a real wildcard value). The OrcaSlicer filament
  *preset* used for slicing comes from the matched `printer.loaded_filaments` slot's `filament_profile` (the operator picks it per
  slot; the config's own `filament_profile` is an optional override). Don't conflate them.
- **A per-printer mismatch never blocks; a fleet-wide one does**: a printer that cannot supply a job's filament is skipped for it (the job stays `queued`, the job
  detail's `filament_match.reasons` say why). When NO printer in the fleet could take the job (compatible and with the filament loaded; every printer counts except a *dead* one, i.e. offline past the
  user's limit, so a queue toggled off, a disabled printer or a fresh restart never blocks anything) the
  unmatched-job sweep blocks it (`block_reason` starts "no eligible printer", one `job.blocked`, a webhook/notification) and releases it again as soon as a match
  exists, because requeue-and-wait cannot fix that. A filament removed *after* the claim is a slice failure (`blocked`).
  Matching is `filament_matching.evaluate` for the single ask, every `filament_map` colour and pinned `tool_index` alike; the chosen
  slots are stored on the config (`slot_plan`) at claim and slicing + deduction follow that plan.
- **Per-printer flags are read from the client, not StartPrintOptions**: vendor `start_print` reads
  `self._bed_leveling` etc. `StartPrintOptions` carries only `plate_id/gcode_path/slot_plan/loaded_filaments`; hardware mappings belong to the printer plugin.
- **Dormant printers (BIZ-251)**: a printer whose plugin is disabled or removed keeps its row and identity, shows `dormant` in
  `/fleet`, and is never ready (`is_printer_ready` false → the queue never claims or starts a job on it and never fails one; like an offline printer it may still pre-slice for it). Never delete
  or rewrite `plugin_id/manufacturer_id/model_id` because a plugin went away. Bundled vendors are `default_enabled=True` so an upgrade
  does not make existing printers dormant; the **mock** plugin is enabled only with `THEMIS_MOCK_PRINTERS=1`, read by core via `plugins/mock/defaults.toml` `[legacy_env]` (the test conftest and the `/themis-start` launcher set it;
  set it yourself if you run uvicorn directly).
- **Cross-capability conformance** (`tests/plugins/conformance.py`, `test_provider_conformance.py`, docs/provider-interfaces.md "Conformance"): a new
  capability gets a `Kit` and inherits the shared host-side checks; `tests/test_plugin_id_boundary.py` + `frontend/src/pluginIdGuard.test.ts` fail on core/UI
  importing or branching on any bundled plugin id (no exceptions). Plugin scenarios that cross boundaries are listed in `docs/plugin-test-matrix.md`
  (a meta-test fails on a row naming a missing test); data lifecycle rules are `docs/plugin-lifecycle.md`.
- **Core names no vendor**: clients/alarms/serializers live in `app/plugins/<vendor>/`; core reaches them through
  `printer_client_factory` + `AbstractPrinterClient` (`tests/test_vendor_extraction_boundary.py` fails on a vendor import outside `app/plugins/`).
- **Every finished project plate gets a result** (`docs/superpowers/plans/2026-11-15-plate-clear-defaults.md`): a person's report (`jobs.outcome = "reviewed"`; `POST /jobs/{id}/results` from the Queue or History) always wins. A plate cleared WITHOUT results gets the Settings default for how its print ended (`print_results.apply_clear_defaults`, run on every `plate-cleared` without `report_later` for every finished unreported project plate of that printer): completed -> `plate_clear_complete` (`assume_good` credits every part, outcome `assumed_good`, correctable later) or `ask` (left awaiting); failed -> `plate_clear_failed` (`assume_failed` requeues / returns every part, outcome `assumed_failed`, final: report, review and requeue answer 409 via `print_results.final`) or `ask` (parts stay reserved). Assumed failures move parts but name no part: they never hold a part and never count toward waivers (`record_and_restore(assumed=)`, `part_waivers.after_failure`). The brake for that case is the printer: after `pause_after_failed_prints` failed prints in a row `_pause_failing_printer` switches its queue off with `printers.queue_paused_reason` and a `printer.paused` notification; a person switching the queue (either way) clears the reason. A test print is never given an assumed result. `report_later: true` on `plate-cleared` (Fleet's and the Queue's "Ready for new work", which only opens the dialog for a waiver test print) clears the plate and applies no default: every unreported plate stays awaiting results, marked `plate_closeout.check_later` so later bare clears skip it too. A cancel by a person is not a print result.
- **Pool plates never loop parts**: A pool plate cancelled before printing (slice failure, block, upload/start error) is remembered by `queue_engine._pool_plate_dropped`: its items are not packed again for THAT printer for `POOL_RETRY_DROPPED_S` (15 min, in memory) — other printers and the pool's other items carry on (`preference.defer_pool` waits for neither such a printer nor one its waivers stopped). Without it the printer re-packs, re-slices and cancels the same plate every cycle.
- **Printer part waivers (BIZ-365)**: a printer that failed a part `queue_config.waive_after` times is waived for it (`part_waivers`, keyed by the part — file content hash + kind + plate/object — so in every project). The claim loop skips (never blocks) a job carrying a waived part; at `waiver_stop_at` waived parts the printer claims nothing (the printer's own `waiver_flag_at` / `waiver_stop_at`, else the fleet-wide `queue_config.waiver_flag_at` / `waiver_stop_at` from Settings; 0 = off — `part_waivers.fleet_limits` + `stopped`/`flagged`), and while `test_print_job_id` is set it claims only that test print. The unmatched sweep blocks a job every eligible printer is waived for. The waived-part skip runs before the head-of-line `slice_failed` block: a waived job never stops the printer looking further, even if it also failed to slice there. A stale test-print pointer (its job gone, cancelled, failed or reported) is dropped at claim; `DELETE /printers/{id}/test-print` cancels one. Only a person clears a waiver (Clear / Clear all / a good test print); maintenance never does.
- **Cancel ↔ stop are bidirectional**: cancelling an active job stops the printer; stopping a printer
  reconciles its running job → `cancelled`. Keep both directions wired when touching either.
- **Head-of-line queue**: a job that can't run blocks; the engine does **not** skip to a runnable job
  behind it. Intentional (predictable order). Change only in `_try_claim_for_printer` with intent.
- **Auth is mandatory, not opt-in**: every `/api/v1/*` route (new or existing) must carry
  `Depends(require_scope("<scope>"))`, and the scope must exist in the hardcoded `SCOPES` registry in
  `app/auth.py` — there's no auto-derivation, forgetting either half means an unprotected route or a
  crash on an unknown scope. There is **no** bootstrap hatch any more: an empty `api_keys` table is not
  open access. Don't hand-roll an exception. The one deliberate exception is
  `app/api/routes/public.py`'s `GET /api/v1/public/projects/{token}` — addressed by an unguessable
  per-project token instead of a scope, by design; it's the sole route in that file and the file exists
  specifically to keep that exception isolated and auditable. `app/api/routes/session.py`
  (`POST /auth/login`, `GET /auth/me`, `POST /auth/recover`, `POST /auth/recover/confirm`) is also
  unauthenticated by design — login/recovery is how a browser gets a key. **Admin account**: one
  `admin_account` row, created on first boot with no password; `POST /auth/login` with username
  `admin` mints an admin session (all scopes except `customer`). **Local mode**: requests whose socket
  peer IP is in `THEMIS_LOCAL_NETWORKS` (comma-separated CIDRs, default `192.168.0.0/16`; add
  `100.64.0.0/10` for Tailscale) are full admin with no key **while `admin_account.allow_local_login`**
  (Settings → Admin account; can only be turned off once a password is set) —
  `auth.local_admin_allowed` → `local_admin_key()`. A valid presented key always wins, so a customer
  signed in on the LAN stays a customer (HTTP and `/ws` alike). `/api/v1/admin-account` is admin-only
  (local admin, `THEMIS_BOOTSTRAP_KEY`, or an admin session — not a scoped staff key). Admin password
  ≥ 8 chars; failed `/auth/login` + `/auth/recover/confirm` are throttled per client IP
  (`services/login_throttle.py`, 10 per 15 min, in-memory). **Offline recovery**:
  `docker compose exec themis python -m app.admin reset-password` (prints to the terminal) /
  `allow-local-login`, or `/auth/recover` which writes a single-use 15-min code to the log (read with
  `docker compose logs themis`; never over HTTP; a live code is never replaced; 5 wrong guesses burn
  it). Old full-access API keys (e.g. pre-upgrade "Browser" keys) keep working when local sign-in is
  turned off — the Admin account page counts and warns about them. Only the peer IP is trusted, never proxy headers — a
  reverse proxy or Docker NAT gateway (e.g. Docker Desktop's `192.168.65.x`) whose own IP is in range
  makes every request local; check `request.client.host` in the deployed container before relying on it. **Customer sessions**
  are `api_keys` rows with `customer_id` set and scopes `["customer"]`; portal routes use
  `require_customer` and must filter by that `customer_id`. Frontend: every `api/*.ts` call goes
  through `apiFetch`/`withKeyParam` (`api/client.ts`), never raw `fetch`, or it silently 401s once a key
  exists — except the public share page (`SharedProjectScreen`), which deliberately uses a plain
  `fetch()` since it has no API key and must not touch the authenticated client's 401/403 handlers.

## Dev-environment traps

- **Use python.org Python for the venv, NOT the Microsoft Store build.** The Store Python runs in an
  AppContainer sandbox that hides `Program Files` (OrcaSlicer exe → `[WinError 2]`), redirects the pyc
  cache, and breaks `uvicorn --reload` (the reload worker is spawned through the sandbox). Rebuild
  `.venv` from `C:\Users\<you>\AppData\Local\Programs\Python\Python313\python.exe` if slicing/reload act
  haunted.
- **`npx tsc --noEmit` checks NOTHING here.** The root `frontend/tsconfig.json` is references-only; a
  no-emit run on it type-checks zero files. Always use `npm run build` or `npx tsc -b`.
- **Config is platform-aware.** `config.py` holds only core settings (e.g. `THEMIS_DATA_DIR`, `FFMPEG_EXECUTABLE`);
  no Orca symbol remains (`ORCA_EXECUTABLE`/`get_orca_executable` went with the thumbnail regen, BIZ-284). Vendor/provider
  config (e.g. the Laminus URL) is the plugin's setting, not config.py or compose; plugins must not read env vars
  themselves: core resolves env-derived values and hands them over (`PluginContext`, `defaults.toml` `[legacy_env]`; see
  docs/plugins.md "Configuration and defaults"). `tests/test_plugins_do_not_read_environment.py` enforces it (allowlist: `plugins/installer.py`).
- **Stale routes / 405s** usually mean the dev server didn't reload (often the Store-Python issue above)
  — restart uvicorn before debugging the route.
- **OrcaSlicer config dir is bind-mounted read-only** in Docker (`%APPDATA%\OrcaSlicer`). Don't write to
  it.

## Running things

```
# Backend (from backend/, python.org venv active)
uvicorn app.main:app --reload --port 8001
pytest -n auto                  # all, one worker per core (CI: the same in 3 `THEMIS_TEST_SHARD` shards balanced by `tests/test_durations.json` (refresh: `tests/sharding.py` docstring), coverage combined, fails under `[tool.coverage.report] fail_under` in pyproject.toml)
pytest tests/services/test_bambu_mqtt.py -v   # the Bambu client now lives in app/plugins/bambu/client.py

# Frontend (from frontend/)
npm run dev                     # :5173, proxies /api + /ws → :8001
npm run build                   # tsc -b && vite build  (this is the real type-check)
npx vitest run                  # tests (CI: `npm run test:cov`, thresholds in vitest.config.ts)
npx playwright test             # e2e specs (mocked API; `e2e/mock-api.ts`)
```

### Tests clean up after themselves

A run on a developer's machine leaves no test files or folders behind, whether it passes or fails.

- **pytest:** `tests/run_dir.py` puts everything a run writes (`tmp_path`, `tempfile`, subprocesses, `THEMIS_DATA_DIR`) in one
  `<temp>/themis-tests-*` folder and removes it at the end; the next run removes what a killed one left. So never hard-code
  `/tmp` or a repo path as a place to write: use `tmp_path` or `tempfile`. `THEMIS_TEST_KEEP=1` keeps the folder and prints it.
- **Playwright:** `scripts/leaveNothing.ts` removes `test-results/` after a passing run (`--list` touches nothing; a failing one keeps its traces until
  the next run) and the real backend's data dir always.
- **Printer checks** keep `captures/` only when a check fails, or with `--keep-capture`. **`verify` skill:** `down` removes
  `.claude/verify-run/`, or keeps its evidence with `--keep-evidence`.
- Not removed, because they are tool caches or the report you asked for: `.pytest_cache`, `__pycache__`, `node_modules/.tmp`,
  Playwright's and Node's compile caches in the temp folder, and `.coverage` / `frontend/coverage/` from a coverage run.
- `<data>/job-history/` is not test output: it is the job history of the Themis that data dir belongs to, and its
  `README.txt` says so. Tests write theirs inside the run's own folder.

## Style conventions

- `HTTPException(404, "message")` — **positional** detail (matches existing routes).
- Backend route module: Pydantic `*Create`/`*Patch` + `_to_dict` serializer + `_get_or_404` +
  `Depends(get_session)`.
- Frontend: TS strict + `noUnusedLocals`/`noUnusedParameters` — unused imports fail the build. Cast job
  status to `StatusKey`/`as never` at `StatusPill` sites (job statuses exceed the styled `StatusKey`
  set). Guard post-await `setState` with an `alive`/unmount flag in hooks.
- Route order: Starlette matches in declaration order, so a literal path (`/items/reorder`) must be declared
  before its `/{param}` sibling (`/items/{item_id}`) or the param route swallows it (was a real bug). A list query
  param on a GET needs `Query()`; `tests/test_openapi_contract.py` fails any GET/HEAD/DELETE with a request body.
- Tests: pytest-asyncio with the `client` fixture; the shared `session_factory` is a per-test SQLite **file** with
  the app's connect pragmas (FKs on, separate connection per session) — never `:memory:` (one shared connection,
  no FKs). Factories in `tests/conftest.py` (`create_printer`, `create_job`, `upload_3mf`, `make_3mf`; `make_3mf_bytes`
  uses fixed zip timestamps so content hashes are stable); `tests/waiting.py` `wait_until` instead of `sleep`.
  Frontend: Vitest + Testing Library with `src/test/fetchStub.ts` (or `vi.stubGlobal('fetch', …)`) and a `FakeWS` stub.
  A response field the FE reads is typed from the generated `schema.gen.ts` (see § Types).
  Golden files (BIZ-204): `tests/golden.py` `assert_golden(name, value)` pins wire format byte-for-byte in `tests/golden/`
  (`UPDATE_GOLDEN=1` regenerates; mask timestamps with `mask()`); `tests/v032_fixture.py` builds a seeded v032 DB for migration tests.

## Git

Commit only when asked; branch off `develop`, not `main` (see root `CLAUDE.md` § Git workflow);
`Co-Authored-By` trailer. Update the relevant `docs/agent/*` doc in the same change (or run the
`themis-docs-sync` skill) so the reference doesn't drift.

## Types

- **Closed string sets are `StrEnum`s** in `backend/app/enums.py` (`JobStatus`, `EstimateStatus`, `PrinterState`). Compare and assign
  members, never literals; a member equals its stored string, so DB values and JSON are unchanged. ORM columns stay `String`
  (annotated `Mapped[JobStatus]`, never SQLAlchemy `Enum`: no CHECK, no migration) and read back as plain `str`. Raw SQL text still
  spells the literal. `tests/test_enums.py` pins every value; changing one needs a data migration.
- **Closed response strings are `Literal`s** (`backend/app/api/schemas/literals.py`), and a value is only typed that way once it is validated
  where it ENTERS: a request body is a `Literal` (422 on a stranger; check the frontend and documented clients first); a plugin- or
  provider-supplied value (alarm `severity`, a manifest's `ui.mode` / `nav_placement` / capability `mode`, a slicing provider's nozzle
  `flow`, a printer plugin's `print_artifact_kind`) goes through `app/closed_values.coerce_closed`: unknown -> the documented default (alarm severity fails safe to the HIGHEST, never `info`) plus a
  one-time warning, never a crash and never a refused plugin load. A stored column that had no write validation gets a data migration
  (v086) before the response is typed. A new alias needs a row in `tests/api/test_response_literals.py` and a boundary test.
- **Typed IDs** (`backend/app/ids.py`: `PrinterId`, `JobId`, `ProjectId`, `FileId`, `OrderId`, `CustomerId`, `GroupId`, `ProjectItemId`, `SlicedVersionId`, `PaymentId`, `TagId`; `SpoolId`/`MaterialId` name provider-owned
  strings and are not on ORM columns): `NewType`s over the stored value, so pyright rejects a `JobId` where a `PrinterId` is expected. Types only:
  runtime is the plain int and bodies are byte-identical. Each int ID also emits `"x-id-kind": "<kind>"` in `openapi.json` (type stays `integer`; the
  pydantic hook is set in `ids.py`), so annotate response/request fields and path/query params with the NewType, not `int`
  (`tests/test_openapi_contract.py` pins it). The frontend turns the hint into branded types (below). ORM PK/FK columns are `Mapped[PrinterId]` etc. (registered in `Base.type_annotation_map`
  in `database.py`), so ids read off a row arrive typed. Annotate signatures (`job_id: JobId`) and pydantic/path fields (`Optional[JobId]`) instead of
  wrapping; wrap `PrinterId(raw)` only where a raw int enters with no annotation to carry it (an event-envelope entity, a sentinel probe). Use `JobId`
  for ids in `list[...]`/`dict[...]` params too: those containers are invariant, so a `list[int]` won't accept a `list[JobId]`. Inventory
  provider ids stay plain strings.
- **Frontend branded IDs**: `npm run gen:api` (`frontend/scripts/genApi.mjs`, options in `genApiOptions.mjs`, shared with the staleness test) maps `x-id-kind`
  to `PrinterId`/`JobId`/`ProjectId`/`FileId`/`OrderId`/`CustomerId`/`GroupId`/`ProjectItemId`/`SlicedVersionId`/`PaymentId`/`TagId` (`src/api/ids.ts`: `number & { __brand }`) in both generated files, so passing one kind where
  another is expected fails `tsc -b`. Use the `asPrinterId(n)` etc. constructors ONLY where a raw number enters (a route param, a `<select>` value, a
  string-keyed view model, a test fixture); never to silence a mismatch between two real ID kinds. A new ID NewType = a backend `_tag_int_id` entry, a
  `BRANDS` entry and an `ids.ts` brand.
- **Every route declares its response** (type-safety track R): a pydantic model in `backend/app/api/schemas/<area>.py` (shared
  pieces in `schemas/common.py`), set as `response_model=` on the route, or `status_code=204` with no body.
  `tests/api/test_routes_have_response_models.py` fails for a route without one (a `-> dict` annotation does not count: it declares
  nothing) unless it is in `tests/api/response_model_allowlist.txt`, which only shrinks and gives a reason per line. Binary/stream
  routes (`FileResponse`, `StreamingResponse`), relayed plugin routes and plugin-mounted routers stay on it with that reason; no phase tags
  remain (type-safety track R is complete).
- **A model reproduces today's body exactly.** FastAPI validates the returned dict against the model and drops undeclared keys, so:
  - Declare every key the route returns. No `extra="forbid"` on a response model (that is a request-side check); the guard is the
    parity recording below. A shape a plugin extends (live printer state) uses `OpenModel` (`extra="allow"`).
  - Numbers whose Python type varies use `Number` (`int | float`): a plain `float` field turns `1` into `1.0`. Use `float`/`int` only when
    the value is always that type.
  - Free-form objects (a plugin's config, a JSON column) are `JsonObject` (`dict[str, JsonValue]`); do not force a model on them.
  - A key that is sometimes absent (not `null`) needs `response_model_exclude_unset=True` on the route: unset fields are skipped,
    explicit `None`s stay. Give those fields a `= None` default. `exclude_none` is wrong for a key that must stay `null`.
  - Status strings stay `str` where a plugin may return its own value (fleet `state`); use the `StrEnum`s only where the backend owns the set.
  - A plugin-owned dict (a plugin's settings values, a schema tab's document, a connection-test `version`/`state`) is `JsonObject` /
    `JsonValue`; `JsonValue` alone does not satisfy the route test, so a whole-body bag is an `OpenModel` with its few known keys optional.
    `JsonValue` rejects what FastAPI used to encode silently (a pydantic `PydanticUndefined`, a `Path`, an enum): run such a value through
    `jsonable_encoder` in the route's builder so the body stays byte-identical.
  - No datetime fields yet: routes return stored ISO strings and the models keep them `str`. A `datetime` field would re-render
    (`Z` vs `+00:00`, microseconds), so add one only with a parity run proving the bytes are unchanged.
- **Parity check** (run for any route you give a model): record the unchanged branch with `THEMIS_RECORD_RESPONSES=<dir> pytest -n auto`,
  make the change, record again into another dir, then `python backend/scripts/response_parity.py <before> <after> --routes "* /api/v1/area*"`
  must report 0 differences. The recorder (`tests/response_recorder.py`) is inert unless the env var is set, writes one
  `<dir>/<worker>.jsonl` per xdist worker, and masks test IPs, UUIDs, API keys and datetime digits (the zone suffix is kept, so a
  `Z`/`+00:00` change shows). A few responses depend on timing (a mock printer's `connected` right after create): record the
  baseline twice and pass the second as `--also-before`.
- **Frontend response types come from `openapi.json`** (type-safety track F). `npm run gen:api` (in `frontend/`) writes
  `src/api/schema.gen.ts` (responses) and `src/api/schema.request.gen.ts` (the same spec with `--default-non-nullable false`, so a field the
  server defaults is optional: what `api` in `client.ts` types requests against); `schema.gen.test.ts` fails when either is stale, so
  regenerate and commit both with any `openapi.json` change. A call is `request(api.POST('/api/v1/x/{id}', { params: { path: { id } }, body }))`
  with the module's `makeRequest(toError)` supplying its own error message; a body type aliases `RequestSchemas['XIn']`.
  A migrated `src/api/*.ts` module exports `type X = Schemas['XOut']` (`src/api/schemaTypes.ts`); where the backend declares a field as
  free-form JSON (`unknown`: `loaded_filaments`, `topology`, a connection field list) narrow it with `Refine<Gen, { field: Shape }>`
  rather than a hand-written copy, and prefer typing the field in the backend model so the override can go. Tests build partial rows
  with `fleetPrinter()` / `apiPrinter()` / `apiJobOut()` / `apiJobDetails()` (`src/test/apiFixtures.ts`).
  Every `src/api` module's response types are generated, except plugin-owned/free-form shapes (`uiSchema.ts`/`TabSchema`, the Laminus
  catalog passthrough in `orca.ts`) and WebSocket payloads. `contracts/response-keys.json` is gone: `tsc` plus the staleness test replace it.
  `ApiJob` is the one deliberate superset: `/queue`, `/jobs` and the job mutations return different shapes, so only their shared keys are
  required; mutations return `ApiJobOut` (the full `JobOut` row).
