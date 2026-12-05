# Type safety: phased plan for delegated execution

## Goal
Catch contract drift and ID or None mix-ups at type-check time, not in review or in production. Five tracks:
1. Type-check the backend.
2. Give every route a typed response model.
3. Generate the frontend API types from `openapi.json`.
4. Make the frontend compiler and linter stricter.
5. Use typed IDs, and decode payloads at the edges.

## Baseline (measured 2026-11-28 on `develop`)
| What | Count |
|---|---|
| pyright 1.1.414 `standard` errors in `backend/app` | 449 (services/queue 172, api/routes 97, services/* 68, services/inventory 28, plugins ~85) |
| Routes with `response_model` | 16 of 260 (settings 7, library_catalog 6, projects 3) |
| `dict[str, Any]`-style returns in `app/` | ~400 |
| Frontend: hand-written API modules in `src/api/` | 29 files, ~6k lines |
| Frontend: `noUncheckedIndexedAccess` errors | 577 (131 in non-test files) |
| Frontend: `no-explicit-any` | off; 3 uses outside tests |
| Contract keys in `contracts/response-keys.json` | 56 |

## Orchestration protocol (main session)
Per phase, in this order:
1. **Branch.**
   - Phase 1: start `claude/great-volta-xo57x0` from `origin/develop`.
   - Every later phase: restart that branch from the new `origin/develop` once the previous PR has merged.
   - The session can push to that one branch only, so it stands in for `feature/*`. It is reset rather than deleted after each
     merge, and only after `git merge-base --is-ancestor <branch> origin/develop` confirms the merge.
2. **Delegate.** Spawn one fresh `general-purpose` agent with `model: sonnet`, in the foreground. Use the brief template below
   and hand over by reference only: this file, the phase ID, and the review checklist path. Do not paste code.
3. **Verify the gates.** The main session re-runs the phase's gates itself and reads only the tail of the output. If a gate is
   red, send the failure back to the same agent with `SendMessage`, at most twice. After that, stop and report to the user.
4. **Review.**
   - The main session reviews `git diff origin/develop...HEAD` against `docs/agent/backend-review.md` and/or
     `frontend-review.md`. It reviews the tests too: a test that can't be made to fail is a defect. The user asked for the main
     session to review, which replaces CLAUDE.md's separate reviewer subagent.
   - Read the `--stat` first, then the risky hunks in full. Skim mechanical hunks.
   - Fix Important findings through the agent (`SendMessage`), not by hand, unless the fix is a few lines.
5. **Transparency check.** A phase is *transparent* if users can see no change: same responses byte for byte, same UI, same
   behaviour. Every phase below is planned as transparent except E2.
   - If the review or the parity report shows a user-visible change, the phase is not transparent. Open the PR **without**
     auto-merge and ask the user.
6. **PR.**
   - Write `.claude/review-state.json` (`{"sha": HEAD, "verdict": "clean", "checks": "pass"}`).
   - Push, then open the PR into `develop` with `mcp__github__create_pull_request`, using the repo template if one exists.
   - Enable auto-merge (merge commit; squash is disabled). If enabling auto-merge errors, say so and leave the PR open.
   - Call `subscribe_pr_activity`.
7. **Wait for CI.** End the turn and let the PR events wake the session. Do not poll.
   - If CI goes red, hand the log to a fresh sonnet fix agent: the phase brief plus the failing job's log. Give it 2 attempts,
     then ask the user.
   - If `develop` moved and the PR conflicts, merge `develop` in (no rebase).
8. **After the merge:** unsubscribe, then go to step 1 for the next phase. No Linear issue covers this work, so skip the Linear
   sync.

**Context budget.**
- The main session keeps no phase diff in context once it has reviewed it.
- Agents return at most 40 lines: changed files with one line each, the gate tails, any deviations, and open questions.
- No agent reads this whole plan: it reads the shared rules plus its own phase section.

### Agent brief template
```
You are implementing phase <ID> of docs/superpowers/plans/2026-11-28-type-safety.md in /home/user/themis on branch
claude/great-volta-xo57x0 (already checked out at the tip of develop). Read the "Agent rules" section and the "<ID>" section of
that file, CLAUDE.md, and <checklist path>. Do only that phase's scope. Run every gate the phase lists until green, then commit
(do not push). Reply in <=40 lines: files changed (one line each), last lines of each gate, deviations from the plan, open
questions.
```

## Agent rules (every phase)
- **Scope:** stay in the phase. No drive-by refactors, renames or reformatting outside the files the phase names.
- **No behaviour change:**
  - Response bodies stay byte-identical, apart from key order where the phase says so.
  - No UI change. No change to migrations or DB values.
  - If a change is unavoidable, stop and report it rather than doing it.
- **Ratchets only tighten:**
  - Never lower `fail_under`, a vitest threshold, or the pyright baseline count.
  - Never raise `--max-warnings`.
  - Never add `# type: ignore` or `# pyright: ignore` without an error code and a reason (`# pyright: ignore[reportX] -- why`).
  - Never use `cast(Any, …)` to silence the checker.
- **Tests:** every behaviour-relevant change gets a test that fails without it. A pure type annotation needs none, because the
  type-check gate covers it.
- **Contracts:**
  - When routes, params or schemas change, regenerate `openapi.json` with `python scripts/export_openapi.py` from the repo root.
  - Update `contracts/response-keys.json` whenever a consumed field is added or renamed.
- **Docs:** if the phase adds a convention, add it to `docs/agent/conventions.md` (§ Types, new section).

### Gate commands
- **Backend** (`cd backend && . .venv/bin/activate`; first time: `python -m venv .venv && pip install -U pip setuptools wheel &&
  pip install -e ".[dev]"`):
  - `ruff check .`
  - `pyright` (from phase B1 on)
  - `pytest -ra -n auto --cov`
- **Frontend** (`cd frontend`, `npm ci` first time):
  - `npm run lint`
  - `npm run build`
  - `npm run test:cov`
  - `npm run test:e2e -- --trace off`
- **Contract:** `python scripts/export_openapi.py && git diff --exit-code openapi.json`. Run it after committing the regenerated
  file.
- **Real-backend e2e** (every R phase; CI runs it, and R1's first push failed it): `cd frontend && npm run build`, then run
  `playwright.real.config.ts` with `THEMIS_TEST_PYTHON=../backend/.venv/bin/python`. The pinned Playwright browser isn't
  installed here, so use a scratch config (do not commit it) that sets
  `launchOptions: { executablePath: '/opt/pw-browsers/chromium' }` on its project.

Each phase names the gate sets it must pass.

---

## Track B: backend type-checking

### B1: pyright in CI, with a ratcheted baseline
- **Scope:**
  - Add `pyright` to the `dev` extras.
  - Add `[tool.pyright]` to `backend/pyproject.toml`: `include=["app"]`, `typeCheckingMode="standard"`,
    `pythonVersion="3.11"`, `venvPath="."`, `venv=".venv"`.
  - Add `backend/scripts/pyright_ratchet.py`. It runs `pyright --outputjson`, counts errors per file, and compares them with the
    committed `backend/pyright-baseline.json` (`{path: count}`). It fails if any file's count rises, or if a file not in the
    baseline has errors. It prints the files that improved, and `--update` rewrites the baseline with lower counts only. A
    per-file count is used instead of a pyright-native baseline so that pyright upgrades don't churn it.
  - Add a CI step after `ruff check` in `.github/workflows/ci.yml`. CI has no `.venv`, so it passes the interpreter with
    `--pythonpath "$(which python)"`. Make the script take that flag through.
  - Add a test for the ratchet script, using fake pyright JSON: a rise fails, a drop passes, and `--update` never raises a count.
- **Gates:** backend.
- **Size:** small. **Transparent:** yes.

### B2: clear the services/queue type debt (172 errors)
- **Scope:**
  - Fix the pyright errors in `app/services/queue/` and `app/services/queue_engine.py`. Expected kinds:
    `reportAttributeAccessIssue` (often SQLAlchemy `Result`/`Row` typing), `reportArgumentType`, Optional access, and
    possibly-unbound variables.
  - Prefer real fixes: narrowing, correct return types, `Mapped` usage. A `None` that was really possible needs a guard *and* a
    test that hits it.
  - Lower the baseline with `--update`.
- **Gates:** backend.
- **Size:** medium. **Transparent:** yes. If a fix changes behaviour (a real bug), the agent reports it and the main session
  treats the phase as not transparent.

### B3: clear the api/routes and top-level services type debt (~165 errors)
- **Scope:** as for B2, for `app/api/` and the top-level modules in `app/services/` (`*.py` directly in `services/`). Lower the
  baseline.
- **Gates:** backend.
- **Size:** medium. **Transparent:** yes (same caveat as B2).

### B4: clear the remaining debt, then gate on zero errors
- **Scope:**
  - Fix the rest: `services/inventory`, `services/providers`, `plugins/**`, `eventing`, `migrations`, root modules.
  - When the baseline is empty, delete it and the ratchet script, and gate CI on plain `pyright` (zero errors).
  - Add one line to the CLAUDE.md Commands section (`pyright` after `ruff check .`).
- **Gates:** backend.
- **Size:** medium. **Transparent:** yes.

### B5: status and kind enums
- **Scope:**
  - Add `StrEnum`s in a new `app/enums.py` for the job status, job_printer_config slice state, printer state, and any other
    column compared against string literals. Find them with `grep -rn 'status ==\? *["\x27]' app`.
  - Type the ORM columns as `Mapped[JobStatus]`, keeping the DB storage as plain strings.
  - Replace the literal comparisons and assignments.
  - Pydantic models that expose these fields use the enum, so OpenAPI gets the `enum` values.
  - Add a test that every enum value equals today's literal, so no DB value changes.
- **Gates:** backend, contract.
- **Size:** medium. **Transparent:** yes. The wire values are identical, and OpenAPI gains `enum` lists.

## Track R: typed response models
All R phases follow the same recipe. For each route in scope:
1. Define a pydantic response model, in `app/api/schemas/<area>.py` (create it in R1).
2. Set `response_model=` on the route. For routes that return no body, use `status_code=204` and `response_class=Response`.
3. Where a service returns `dict[str, Any]` that ends up in the response, return the model or a `TypedDict` instead.

**Parity rule:**
- Pydantic drops undeclared keys. It may also change how datetimes render (`Z` vs `+00:00`) and int vs float, and it emits
  `None` for optional keys that were absent before.
- Every model must reproduce today's body exactly. Use the base classes and serializer settings in `app/api/schemas/common.py`
  (R1): no `extra="forbid"`.
- **States the tests don't reach:** the parity check only sees bodies the suite produces. Before marking a field required, read
  the code that builds the dict and check every state it can be in: no live status yet, offline, dormant, a plugin that omits
  keys. In R1, the fleet model required live-telemetry keys that a freshly added printer doesn't have, so `GET /fleet` returned
  a 500 in e2e. A field that can be absent is `X | None = None`, served with `response_model_exclude_unset=True`.
- Run the parity check below before committing.

**Parity check:** R1 builds it, and later phases reuse it.
- Add an opt-in recorder to the `client` fixture in `backend/tests/conftest.py`. When `THEMIS_RECORD_RESPONSES=<dir>` is set,
  each test writes `{test id, method, path template, status, canonical JSON body}` to `<dir>/<worker>.jsonl`. Mask volatile
  values with the existing `tests/golden.py` `mask()` conventions.
- Add `backend/scripts/response_parity.py <before-dir> <after-dir> [--routes <glob>]`. It diffs the two recordings and exits
  non-zero on any difference for the routes in scope.
- Agent procedure: record on the unchanged branch, make the change, record again, and run the parity script. Paste its summary
  line into the report.

### R1: infrastructure + fleet and printers (26 routes)
- **Scope:**
  - The parity recorder and parity script, with a test for the script.
  - The `app/api/schemas/` package and the serializer conventions: the datetime encoding that matches today's output, and the
    rule for when to use `exclude_none`. Document them in `conventions.md` § Types.
  - `tests/api/test_routes_have_response_models.py`. It walks `app.routes`, and every `APIRoute` not in
    `tests/api/response_model_allowlist.txt` must have a `response_model`, or be 204 with no body. The allowlist must only
    shrink, so the test also fails if a listed route already has a model.
  - Convert `fleet.py`, `printers.py`, `printer_plate.py`, `printer_topology.py` and `printer_image.py`. Binary and image
    responses use `response_class` and stay in the allowlist with a reason.
- **Gates:** backend, contract.
- **Size:** medium-large: infrastructure plus a pilot.

### R2: printer controls, files, models, cameras (28 routes)
- **Scope:** `printer_controls.py`, `printer_files.py`, `printer_models.py`, `printer_camera.py`, `cameras.py`,
  `printer_model_slicer_profiles.py`. Shrink the allowlist.
- **Gates:** backend, contract.
- **Size:** medium.

### R3: jobs and queue (29 routes)
- **Scope:** `jobs.py`, `job_actions.py`, `queue.py`, `job_fields.py`, `slicer_sends.py`, `events.py`. Shrink the allowlist.
  Services: `job_details.py`, and the queue read models.
- **Gates:** backend, contract.
- **Size:** medium.

### R4: projects (29 routes)
- **Scope:** the 7 untyped routes left in `projects.py`, plus `project_children.py`, `project_groups.py` and
  `project_generate.py`. Services: `project_review.py`, `project_groups.py`, `job_costs.py`.
- **Gates:** backend, contract.
- **Size:** medium.

### R5: customers, portal, orders, payments, labor, public (23 routes)
- **Scope:** `customers.py`, `customer_portal.py`, `orders.py`, `payments.py`, `labor.py`, `public.py`. The portal and public
  routes are unauthenticated, so keep `extra="forbid"` strict: a model that leaks an internal field is a defect.
- **Gates:** backend, contract.
- **Size:** medium.

### R6: files and tags (24 routes)
- **Scope:** `files.py` and `tags.py`. Upload and download routes keep their streaming response classes and are listed in the
  allowlist with a reason.
- **Gates:** backend, contract.
- **Size:** medium.

### R7: inventory (22 routes)
- **Scope:** `routes/inventory.py`. Models reuse the `InvMaterial` and `InvSpool` capability dataclasses where the shapes match
  (`app/plugins/capabilities/filament_inventory.py`). The provider boundary tests must stay green: no provider import in core.
- **Gates:** backend, contract.
- **Size:** medium.

### R8: settings, plugins, Laminus, capabilities (26 routes)
- **Scope:** the 4 untyped routes left in `settings.py`, plus `plugins.py`, `plugin_install.py`, `laminus.py` and
  `capabilities.py`. Plugin-defined settings stay a typed envelope, with `dict[str, JsonValue]` for the plugin's own fields.
  Routers that plugins mount themselves are out of scope; list them in the allowlist with a reason.
- **Gates:** backend, contract.
- **Size:** medium.

### R9: admin and operations, then close the allowlist (31 routes)
- **Scope:** `maintenance.py`, `alarms.py`, `webhooks.py`, `api_keys.py`, `admin_account.py`, `session.py`. By the end, the
  allowlist holds only routes with a written reason.
- **Gates:** backend, contract.
- **Size:** medium.

## Track F: generated frontend types
Start only after R9 has merged, so that `openapi.json` is complete.

### F1: codegen + pilot
- **Scope:**
  - Add `openapi-typescript` as a dev dependency, pinned exactly, at a version at least two weeks old.
  - Add an `npm run gen:api` script that writes `src/api/schema.gen.ts` from `../openapi.json`, plus a vitest test that fails
    when the generated file is stale. To build it, regenerate into memory and compare.
  - Migrate `fleet.ts` and the printer API modules: their exported interfaces become aliases of
    `components["schemas"][...]`. Keep the exported names, so no screen changes.
  - Make `tsc -b` green. Fix every type error that the generated types expose at the call sites; each one is real drift, so list
    them in the report.
- **Gates:** frontend.
- **Size:** medium. **Transparent:** yes. If a drift fix changes rendering, the phase is not transparent.

### F2: migrate jobs, queue, projects, customers, orders, payments
- **Scope:** the matching `src/api/*.ts` modules, done as in F1.
- **Gates:** frontend.
- **Size:** medium.

### F3: migrate the rest, then retire the hand-kept contract
- **Scope:**
  - Migrate the remaining `src/api/*.ts` modules.
  - Where a module now uses the generated types, the `response-keys.json` entries for it are redundant. Remove them, and remove
    the JSON file plus both contract tests once it is empty.
  - Keep `contract.test.ts`, which checks URLs, unless F4 replaces it.
  - Update the CLAUDE.md Testing § Contracts paragraph and `frontend-review.md`.
- **Gates:** frontend, backend (the backend contract test changes).
- **Size:** medium.

### F4 (optional): `openapi-fetch` client
- **Scope:** move `src/api/client.ts` onto `openapi-fetch`, so path, params and body are typed together, and drop the URL checks
  in `contract.test.ts` that it makes redundant. Run this phase only if the user wants it after F3.

## Track T: frontend strictness

### T1: `noUncheckedIndexedAccess`, non-test code (131 errors)
- **Scope:**
  - Add `tsconfig.strict-check.json`, which extends `tsconfig.app.json`, turns the flag on, and excludes `*.test.*`.
  - Fix every error with real guards or `?.`. Use a non-null `!` only where an invariant guarantees the value; note those in the
    report.
  - Add a lint-style vitest test, or an npm script run by `npm run lint`, that type-checks with that config, so CI holds the
    gain.
- **Gates:** frontend.
- **Size:** medium.

### T2: `noUncheckedIndexedAccess` in tests, then flip the flag (~446 errors)
- **Scope:** fix the test-file errors, turn the flag on in `tsconfig.app.json`, and delete the T1 interim config and check.
- **Gates:** frontend.
- **Size:** medium, and mostly mechanical.

### T3: lint rules
- **Scope:**
  - Turn `@typescript-eslint/no-explicit-any` on as an error and fix the 3 uses.
  - Measure `recommendedTypeChecked`. Turn on, as errors, each rule whose violations can be fixed within this phase. Start with
    `no-floating-promises`, `no-misused-promises` and `await-thenable`.
  - Record the rest in this file under "Deferred" with their counts.
  - `--max-warnings` must not rise.
- **Gates:** frontend.
- **Size:** small-medium.

## Track E: IDs and edges

### E1: typed IDs (backend)
- **Scope:**
  - Add `NewType`s in `app/ids.py`: `PrinterId`, `JobId`, `ProjectId`, `SpoolId`, `MaterialId`, `FileId`, `OrderId`,
    `CustomerId`.
  - Apply them to the ORM primary-key and foreign-key `Mapped[...]` annotations, and to the service function signatures in
    `services/queue/`, `print_start.py`, `printer_manager.py` and `job_details.py`.
  - Pyright must stay at zero errors.
  - Leave the inventory provider IDs alone: providers own them, and they are strings.
- **Gates:** backend.
- **Size:** medium. **Transparent:** yes (types only).

### E2: decode printer payloads at the plugin boundary (NOT transparent)
- **Scope:** per vendor plugin (`bambu`, `elegoo_centauri`, `snapmaker`, `moonraker`), parse the MQTT/websocket status payloads
  into pydantic models before they reach `AbstractPrinterClient` consumers.
- **Malformed payloads:** decide whether they are logged and skipped or partially accepted. This is a behaviour change. Drive
  the tests with `tests/virtual_printers/` and keep `test_verification_suite_against_virtual_printers.py` green.
- **PR:** open it without auto-merge, and give the user a decision note on the malformed-payload policy. Agree that policy with
  the user before the agent starts.
- **Gates:** backend.
- **Size:** medium, per vendor if needed.

## Order
B1 → B2 → B3 → B4 → B5 → R1 … R9 → F1 → F2 → F3 → T1 → T2 → T3 → E1 → (ask) E2 / F4.

Track T is independent of B, R and F, and could move earlier if the user prefers. Phases run one after another either way,
because they share one branch.

## Deferred
- ruff `ANN` rules: pyright `standard` with inference covers most of the value. Now tracked under BIZ-410 (Track Z).
- pyright `strict` per directory: Y4 completed it for `services/queue/`; wider strict is now tracked under BIZ-410.
- Branded IDs on the frontend: Y5 completed them; the remaining IDs and WebSocket payload typing are now tracked under BIZ-410.
- Typed-lint rules from `recommendedTypeChecked` not enabled in T3 (counts non-test / test, 2026-11-30). Enabled instead:
  `no-floating-promises`, `await-thenable`, `no-misused-promises` (X2 later turned `checksVoidReturn.attributes` on; no carve-outs remain).
  - Y2 (2026-12-03) enabled `no-unnecessary-type-assertion`, `require-await`, `no-base-to-string`, `restrict-template-expressions`,
    `unbound-method`, `no-redundant-type-constituents` and `prefer-promise-reject-errors`; none remain deferred from that set.
  - Y3 (2026-12-03) enabled `no-unsafe-member-access`, `no-unsafe-assignment`, `no-unsafe-return`, `no-unsafe-argument` and
    `no-unsafe-call` (src/**, tests included); nothing remains deferred from `recommendedTypeChecked`.

## Track X: follow-ups (requested 2026-12-01)
Each agent runs in its own git worktree (`isolation: "worktree"`): it sets up its own `backend/.venv` and runs `npm ci` in
`frontend/` before its gates. Agents can run in parallel; the main session lands them on the session branch one PR at a time,
merging `develop` in and regenerating `openapi.json` / `schema*.gen.ts` where two phases touch them.

### X1: queue cards read fields `/queue` never sends (bug fix, user-visible)
- QueueScreen reads `project_id`, `not_before` and `estimate_*` from `/queue` rows; `QueueJobOut` has never sent them, so queue
  cards never show the project name, the not-before time or slice estimates. Add them to the backend response (from the same
  source the job detail uses), regenerate the contract, drop the optional fallbacks in the frontend types that hid the gap.
- Tests: a backend test that `/queue` carries each field with the real value; a frontend test that the card renders them.
- Gates: backend + frontend + contract + real-backend e2e.

### X2: `no-misused-promises` for async JSX handlers
- Turn `checksVoidReturn.attributes` back on and fix the ~186 sites without behaviour change (wrap: `onClick={() => void f()}`,
  or a shared helper). No `await`, `.catch` or disable added. Remove the item from "Deferred".
- Gates: frontend.

### X3: drop the test-double shim from `client.ts`
- `liftFake`/`fakeBodies` exist only so tests' bare `{ ok, json() }` fetch doubles keep working. Make those tests answer with
  real `Response`s (via `src/test/fetchStub.ts` `Reply` or `new Response`), then delete the shim. No assertion changes.
- Gates: frontend.

### X4: flaky `e2e/local-inventory.spec.ts:102`
- Fails under parallel load, passes alone. Find the root cause (shared state, ordering, a missing wait) and fix it; no retries,
  no skip, no longer timeout as the fix.
- Gates: frontend e2e (run the full mocked suite several times).

### X5: backend response-schema gaps
- Response models for `PUT /capabilities/{cap}/provider` and `PUT /alarms/settings`; `PluginsOut.selections` as
  `dict[str, str | None]`; `Literal`/`StrEnum` for the string fields the frontend narrows with `Refine` (severity, mode, status,
  kind, scope, …) where the backend's value set is closed, then drop those `Refine` overrides. `GET /laminus/catalog` stays
  allowlisted (pre-serialized bytes). Response bodies byte-identical (parity recorder).
- Gates: backend + frontend + contract + real-backend e2e.

## Track Y: optional hardening (requested 2026-12-03)
Same mechanics as Track X (one worktree per agent, landed one PR at a time). Frontend-wide phases (Y2, Y3, Y5) run one
after another to avoid conflicts.

### Y1: split `e2e/local-inventory.spec.ts`
- The spec is one ~20 s test against a 30 s timeout under 4 workers. Split it into focused tests (shared setup in a fixture or
  `beforeEach`), same coverage, no timeout change. Gates: mocked e2e (spec `--repeat-each=20 --workers=4`, full suite 2×).

### Y2: remaining small typed-lint rules
- Turn on as errors and fix: `no-unnecessary-type-assertion` (autofix, review), `require-await` (tests), `no-base-to-string`,
  `restrict-template-expressions`, `unbound-method`, `no-redundant-type-constituents`, `prefer-promise-reject-errors` (only if
  each fix keeps the rejection value callers observe; else leave and record). No behaviour change. Update "Deferred".

### Y3: `no-unsafe-*` family
- `no-unsafe-member-access`, `-assignment`, `-return`, `-argument`, `-call`: replace `any` flows with real types or `unknown`
  plus narrowing. No behaviour change. Update "Deferred".

### Y4: pyright `strict` for `backend/app/services/queue/`
- Add a strict execution environment / per-directory config for `services/queue/` and fix its errors. Zero errors stays gated.

### Y5: branded IDs on the frontend
- Carry `app/ids.py` NewTypes into OpenAPI (a `format`/`x-` hint per ID type) and brand them in the generated TS types
  (openapi-typescript transform), so a `JobId` can't be passed where a `PrinterId` is expected. No runtime change.

### Y6: validate the remaining open-set strings at their write boundary
- Alarm `severity`/`worst` (plugin-reported), plugin `ui.mode` / `nav_placement` / capability `mode`, `order_type`, trigger `unit`,
  sliced-version `kind`, slicer-mapping `flow`: validate where the value enters (plugin registration/report, request body,
  provider result). Unknown plugin/provider values are logged and mapped to a safe default rather than crashing. Then type the
  response fields as `Literal` and drop the frontend `Refine` overrides. May change behaviour for bad inputs → PR without
  auto-merge, with a decision note.

## Track Z: BIZ-410 follow-ups (2026-12-04)
Checklist items still open after Tracks X and Y; the Deferred items above move here.
- Ruff `ANN` rules.
- Pyright `strict` beyond `services/queue/`.
- Remaining branded IDs (frontend and backend) and typing for WebSocket payloads.
- Plugin detail `settings.events` rendered `null` for a `default_factory` field: fixed (`FieldInfo.get_default(call_default_factory=True)`).
- Remaining plugin/provider-supplied open-set strings validated where they enter (`closed_values.coerce_closed`): plugin
  connection-test `state`, `CuratedSetting.kind` (served as `OverrideSettingOut.kind`) and `MachinePreset.source`; response fields typed
  `Literal`, frontend `Refine` overrides dropped.
- Document the FastAPI pin upgrade steps (CLAUDE.md, `docs/agent/backend.md`).
