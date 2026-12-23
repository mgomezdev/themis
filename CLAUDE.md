# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Communication style
When reporting information, be extremely concise and sacrifice grammar for the sake of concision.

## Git workflow

Simplified Gitflow: `main` (releases only) + `develop` (integration) + `feature/*` (per-change).

- Branch new work off `develop`, not `main`: `feature/biz-NN-description` (keep the tracker ID from
  the linked issue when there is one).
- PR feature branches back into `develop`. Delete the feature branch once merged — don't leave merged
  branches lying around.
- **Auto-merge:** after opening a feature PR into `develop`, enable auto-merge if the repo allows it, so it
  lands once required checks pass: `gh pr merge <PR> --auto --merge` (merge commit — squash is disabled
  here). If it errors (auto-merge off, no required checks, or the PR is already mergeable), say so and
  leave the PR open rather than merging manually. Skip draft PRs, PRs the user wants to review first, and
  `develop`→`main` release PRs unless asked. Auto-merge doesn't replace the post-merge steps: once you see
  the PR merged (or before ending the session if it already is), move the Linear issue to *Done* and delete
  the local branch after the `merge-base --is-ancestor` check.
- **Linear sync:** when working off a Linear issue (tracker ID in the request or branch name), keep its status
  current via the Linear MCP (`save_issue`) following `docs/agent/linear-sync.md`. Skip if the issue has no
  matching workflow state; say so instead of guessing.
- **CI tiers** (`.github/workflows/ci.yml`, `scripts/ci_gate.py`): a PR into `develop` runs the fast set (lint, types, sharded
  backend + coverage floor, frontend unit/lint/build, mocked Playwright, spec, image + `e2e-core`; `e2e-push` only when the
  Ordinus surface moved) and reports `gate`. A PR into `main` and every push also run `e2e-push` and `e2e-full` (real
  OrcaSlicer), nothing may skip, and the PR check is named `release-gate`. A red push run on `develop` is a regression to fix
  before the next release: nothing blocks on it, so check it after your merge lands (a cancelled one only means a
  newer push superseded it while queued; that newer run covers your commit).
- `develop` merges to `main` only to cut a release. No `release/*` or `hotfix/*` branches — this repo
  doesn't carry enough concurrent in-flight work to justify them; revisit if that changes.
- Before deleting any branch, confirm it's actually merged (`git merge-base --is-ancestor <branch>
  develop` or `...main`) — never force-delete an unmerged branch without the user confirming first.
- On a long-lived branch, merge `develop` in whenever it moves (merge, don't rebase a pushed branch).
  PR CI runs on the merge result: `develop` drift turns it red for reasons your diff didn't cause, and a
  merge conflict stops it running at all. Check CI on the PR, not just locally.

## Commands

### Backend
```bash
cd backend
python -m venv .venv && .venv\Scripts\activate  # first time
pip install -e ".[dev]"

# Run dev server (auto-reload)
uvicorn app.main:app --reload --port 8001

# Run all tests (local equivalent of CI: `pytest -ra -n auto --cov` enforces the coverage floor; CI runs it as 3
# `THEMIS_TEST_SHARD=i/3` shards and enforces the floor on their combined coverage — tests/sharding.py, balanced by tests/test_durations.json)
pytest -n auto

# Lint (CI runs it; rules in pyproject.toml [tool.ruff])
ruff check .

# Type-check app/ (CI requires zero errors)
pyright

# Run a single test
pytest tests/api/test_printers_api.py::test_create_printer -v
```

**Upgrading the pinned FastAPI:** bump `fastapi==` in `backend/pyproject.toml`, `pip install -e ".[dev]"`, then `python scripts/export_openapi.py`
(repo root) and `npm run gen:api` (`frontend/`), run the backend and frontend suites, and commit the pin, `openapi.json` and `schema*.gen.ts` together.

> **Windows venv:** build it from the **python.org** interpreter (`py -0` lists them), not the Microsoft Store Python. The Store build's AppContainer sandbox redirects the bytecode cache and `--reload` spawns its worker through it, so code changes don't take effect and subprocess calls fail with `[WinError 2]`.

### Frontend
```bash
cd frontend
npm install          # first time
npm run dev          # dev server on :5173, proxies /api to :8001
npm run build        # production build → frontend/dist/ (`tsc -b` is the real type-check)
npm run lint         # ESLint (eslint.config.js); errors fail CI, and so does a warning beyond `--max-warnings` (a ratchet)
npx vitest run       # unit tests (CI: `npm run test:cov`, enforces the coverage floor)
npm run test:e2e     # Playwright specs against a mocked API
```

### Docker
```bash
docker build -t themis:dev .
docker compose up            # uses .env for APPDATA
docker compose up --build    # rebuild image first
```

## Architecture

Python (FastAPI) backend + React/Vite/TypeScript frontend, single Docker container. FastAPI serves the built React app as static files in production (`THEMIS_STATIC_DIR=/frontend/dist`); in development, Vite's dev server proxies `/api` to the FastAPI process on port 8001. Per-area detail lives in `docs/agent/` (`backend.md`, `frontend.md`, `printers.md`, `data-model.md`); the invariants below are the ones not obvious from the code.

**Vendor/provider boundaries:** printers are one **plugin per vendor** (`backend/app/plugins/{bambu,elegoo_centauri,snapmaker,mock}/`) behind `AbstractPrinterClient`, resolved by `printer_client_factory` from the printer's `plugin_id`; a disabled/removed plugin makes its printers dormant. Filament inventory is a core capability (`inventory.filament`) reached only through the plugin host (`app/plugins/host.py`); Spoolman and Local inventory are the bundled providers. Slicing (Laminus) sits behind `SlicingProvider` in `backend/app/services/providers/`. Core names no vendor and never imports a vendor client or branches on a plugin id — `tests/test_vendor_extraction_boundary.py`, `tests/test_provider_boundary.py` and `tests/test_no_provider_in_core.py` enforce it. Adding a vendor or inventory provider = one plugin package; a slicing provider = one adapter + one registry entry. Nothing else changes. See `docs/printer-interface.md`, `docs/provider-interfaces.md`, `docs/plugins.md`.

**Plugin configuration:** anything specific to a vendor or provider (URLs, paths, executables, credentials, tuning) belongs in that plugin — its settings (stored in the DB, edited on its Settings page) and, for shipped defaults, a plugin-owned config file inside the plugin package (e.g. next to `themis-plugin.toml`). Not in core `config.py`, not in `docker-compose*.yml`, not in `Dockerfile`. A plugin must not read `os.environ` itself and must not introduce plugin-specific env vars. Anything environment-derived that a plugin needs (e.g. `THEMIS_DATA_DIR`) is a core-defined value the plugin gets from Themis (a core accessor/context passed by the plugin host), so there is one place that resolves user overrides — defaults come from the plugin's `defaults.toml` (loaded by the host; `[legacy_env]` maps a deprecated env var, read by core, bundled plugins only), saved settings override them; core-defined values arrive via `PluginContext` (`app/plugins/context.py`). Compose/Docker wiring is only for infrastructure that Themis itself needs (volumes, ports, sidecar services).

**Job history storage (BIZ-441):** anything Themis, or a plugin, creates for a job (the job's sliced gcode and the saved slice versions the slice cache reuses, pack 3MFs, closeout snapshots, future timelapses/photos) belongs in the Themis-owned job history store (`<data>/job-history/`), never the model library. Source material (models, uploads, pre-sliced files the user provides) stays where it is. The job's data holds the links to both, and they must survive a retry. History files keep an `uploaded_files` row whose key starts `job-history:/` (`library_store.history_key`); `get_library_store()` routes those keys to the store, library views/scans exclude them (`UploadedFile.in_history()`). Written once (no overwrite), sha256 recorded at save and checked on cache/pack reuse and closeout reads (mismatch ⇒ `uploaded_files.damaged`, never reused); library rescans/moves/deletes never touch them. Plugins write through `PluginContext.job_history` (`JobHistoryWriter`), not their own `data_dir`. Detail: `docs/agent/backend.md` § Job history storage.

**Queue engine.** A single asyncio background task (`queue_loop`) wakes on an `asyncio.Event`. Queued starts require `queue_on`, live idle status, and a clear plate. Slicing runs in a `ThreadPoolExecutor` so it never blocks the event loop.

**Ready-for-work gate.** Themis commits `awaiting_plate_clear=True` before sending a start command for a queued or direct print. An unconfirmed start keeps the gate across restart. Once the printer is idle and the operator has inspected the plate, Fleet's "Ready for new work" button or `POST /printers/{id}/plate-cleared` releases it.

**Slicing failure recovery:** a slice failure sets the row's `job_printer_configs.slice_failed` and the job `blocked` (never `failed`); a later cycle can rescue it on another eligible printer whose config isn't `slice_failed`, and if none remain it stays blocked until unblocked. `failed` is terminal, set only for an upload/start error after slicing. `POST /jobs/{id}/unblock` clears `slice_failed` so it actually re-slices.

**Cancel ↔ stop:** cancelling a running job stops its printer; stopping a printer reconciles (cancels) the job it was running — the two are linked so neither side gets stuck.

**Laminus / OrcaSlicer:** Themis core holds no Orca or Laminus configuration. The Laminus sidecar owns the OrcaSlicer install and profile directories (the `orca` compose service mounts them); Themis only needs the sidecar URL, which is a setting of the bundled `laminus` plugin (`app/plugins/laminus/`, Settings → Laminus, with a connection test). Presets resolve through the sidecar's catalog (`catalog_service`); compatibility is the preset's `compatible_printers` against the printer's `current_orca_printer_profile` (`SlicingProvider.compatible_presets`; Laminus treats an empty list as universal, as Orca does).

### Database
SQLite (WAL mode) via async SQLAlchemy 2.0 + aiosqlite; schema in `docs/agent/data-model.md`. A job links to at most one order via `jobs.order_id`. Flyway-style migrations live in `backend/app/migrations/`; `runner.py` applies them in order on startup. To add one: create `vNNN_<name>.py` with `version`, `name`, `up(conn)` (and optionally `down(conn)`), then import and register it in `runner.py`.

### Volumes (Docker)
- `/data` — SQLite file + uploaded 3MF files + sliced gcode cache
- Static frontend files served from `THEMIS_STATIC_DIR` (default `/frontend/dist` in container)

## Testing

Recipes live in `docs/agent/conventions.md` (§ Tests) and the two review checklists; the rules that have already bitten this project:

- **Every behavior change gets a test that fails without it.** A test you can't make fail by breaking the
  code (mutate the line and re-run) isn't a test. Assert state (re-read the row / response body), not just
  a status code or "didn't raise".
- **Run a real check before reporting done:** the tests, type-check, or build that exercises your change
  (see Commands). Install missing dependencies (`pip install -e ".[dev]"` in `backend/`, `npm install` in `frontend/`); if a check can't run
  here, say which one and why instead of reporting the change complete.
- **Test DB:** the shared `session_factory` (`backend/tests/conftest.py`) is a per-test SQLite *file* with
  the app's production pragmas (foreign keys ON, a connection per session). Never use `sqlite+aiosqlite:///:memory:`
  (one shared connection, no FKs). Seed parent rows (`create_printer`, `create_job`, `upload_3mf`, …) —
  orphan rows fail. Wait with `tests/waiting.py:wait_until`, never `sleep`.
- **Leave nothing behind:** tests write only to `tmp_path`/`tempfile` (never a literal `/tmp` or `<repo>/data`); the run's folder is
  removed at the end. Detail: `docs/agent/conventions.md` § Tests clean up after themselves.
- **Contracts:** frontend response types are generated: backend `response_model` -> `openapi.json` -> `npm run gen:api`
  (in `frontend/`) -> `src/api/schema.gen.ts`; `src/api/*.ts` alias those types, so `tsc -b` catches a renamed/dropped field.
  Requests go through the typed `api` client (`src/api/client.ts`, openapi-fetch): path, params and JSON body are checked against
  `src/api/schema.request.gen.ts` (same spec, a field with a server default is optional), so `tsc -b` catches a misspelt route or
  body field. Routes it can't type (multipart uploads, a blob download, plugin-named routes) stay on `apiFetch`/`uploadForm`;
  `src/api/contract.test.ts` checks only those URLs against `openapi.json`. Regenerate `openapi.json`
  (`python scripts/export_openapi.py`, from the repo root) when routes, params or response models change (CI diffs it), then
  `npm run gen:api` (a test fails while `schema.gen.ts` or `schema.request.gen.ts` is stale). Free-form (`unknown`) fields are narrowed with `Refine`. `/ws` frames are models too (`backend/app/api/schemas/ws.py`,
  the `WsMessage` union, added to `openapi.json` by `api/ws_openapi.py`; the frontend reads them via `parseWsMessage`): a new or changed
  event is a model change plus an `EVENT_SCOPE_MAP` entry, and `tests/test_ws_messages.py` fails otherwise.
- **Coverage floors are ratchets** (`fail_under` in `backend/pyproject.toml`, thresholds in
  `frontend/vitest.config.ts`): raise them when coverage grows, never lower one to make a change pass.
- **Hardware-dependent protocols:** implement against the *documented* protocol, drive the gate/action tests with a
  virtual printer (`backend/tests/virtual_printers/`), and add a manual check in `backend/protocol_verification/`
  that asserts each assumption the virtual printer encodes against a real device (read-only by default, writes
  opt-in via env, never part of the gates — see its README). `tests/test_verification_suite_against_virtual_printers.py`
  runs those checks against the virtual printers so the suite and the fakes can't drift.
- **Frontend tests:** `src/test/fetchStub.ts` (`stubFetch` + `Reply`) for API-level tests; don't fake
  `setInterval`/`setTimeout` around Testing Library `waitFor` (it hangs) — spy on them instead; flush
  effects (`await act(async () => {})`) before firing window key events.

## Development workflow

Plan and implement directly in one session — no backend/frontend overseer split, no subagent per task, even
for cross-cutting work. For non-trivial changes: design → document → implement → review → commit.

- **Design + document**: `brainstorming` then `writing-plans`, plan saved to `docs/superpowers/plans/`; use `themis-planning` to scope against `docs/agent/` first.
- **Implement**: execute the plan in the main session.
- **Review**: at least one fresh, non-fork subagent, one pass; a pstack review panel (`/interrogate`, models per
  `.claude/pstack-models.md`) is fine. Hand over by reference, not paste:
  base/head SHA, the plan file path, and `docs/agent/backend-review.md` / `docs/agent/frontend-review.md`
  as applicable. It also reviews the tests — a weak or unfalsifiable test is a defect, so a test-only diff still gets a review.
- **Commit**: main session, after addressing whatever the reviewer flags.

**PR gate:** a `PreToolUse` hook (`.claude/hooks/gate-pr-review.js`, wired in `.claude/settings.json`)
blocks `gh pr create` and `mcp__github__create_pull_request` (Bash and PowerShell both covered) unless `.claude/review-state.json` (gitignored)
records `{"sha": "<current HEAD>", "verdict": "clean", "checks": "pass"}` (`checks`: the Commands-section
suites ran green at that sha; `"n/a"` only when the diff touches nothing they cover). Every PR needs a review, trivial ones included. If the marker matches
`HEAD` with `verdict: "clean"` and `checks` `pass`/`n/a`, skip the reviewer and create the PR; if it is
missing, stale, or not clean, review first; if only `checks` is missing, run the suites and set it — no new review. Write `verdict: clean` yourself only after a reviewer pass, once
Critical/Important findings are addressed and the suites are green; any later commit invalidates it. The hook is a forgetting-guard, not a security boundary — raw
`gh api ... pulls` calls bypass it but are still against this policy.

## Review guidelines

Review a change against the checklist(s) for what it touches — `docs/agent/backend-review.md` (backend),
`docs/agent/frontend-review.md` (frontend) — covering this codebase's systemic gotchas (recurring ID
confusions, hand-synced non-API contracts, the queue loop's blocking-I/O constraint). For a
cross-cutting change, verify a shared API field's key matches byte-for-byte between the backend route that
returns it and the frontend code that reads it. Generated types cover routes with a `response_model` and the `/ws` frames
(`WsMessage`, from `backend/app/api/schemas/ws.py`); fields narrowed with `Refine` are still hand-typed, so grep both sides for those.

## Spec & Plans
- Design spec: `docs/superpowers/specs/2026-05-20-themis-print-farm-manager-design.md`
- Implementation plans: `docs/superpowers/plans/`

@.claude/pstack-models.md
