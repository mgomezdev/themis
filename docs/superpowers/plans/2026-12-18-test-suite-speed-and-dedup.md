# Test suite: speed and de-duplication

Goal: cut test runtime and duplicated test code without losing a single assertion, case or incidental protection.

## Measured cost (backend, original suite, 4 xdist workers)

137s wall, ~7 CPU-min. Instrumented hot spots:

| Cost | Calls | CPU |
|---|---|---|
| `build_v032_fixture_db` (migration tests rebuild the same v032 DB) | 64 | 31.8s |
| `load_bundled()` re-run by every `session_factory` | 2993 | 25.5s |
| plugin installer `dry_run` subprocess (same staged plugin, re-imported) | 71 | 25.1s |
| `run_migrations` on fresh DBs | 84 | 13s |
| PBKDF2 at 240k rounds | 146 | 6.7s |
| `test_catalog_utils` flush + second-connection write: 5s `busy_timeout` stall | 1 | 5s |
| `test_full_backup` `sleep(1.05)` to get distinct archive names | 1 | 1s |

## Changes

1. **Migration fixtures cached per process** (`tests/v032_fixture.py: v032_db_at`, `tests/migration_helpers.py: fresh_db_at_head`):
   each version is built once, then copied per test. Four copies of `_migrate_to` became `migrate_to`; six copies of the
   plugins `migrated` fixture moved to `tests/plugins/conftest.py`. `test_migrations.py`'s seven tests that each re-ran
   create_all + the chain twice now share one cached schema and are parametrized per column group (same columns asserted).
2. **`load_bundled()` only when the bundled plugins are not already registered** (`conftest.py: _bundled_registered`).
3. **Plugin `dry_run` memoised** by content hash of the staged tree + entry point; first sight and failures run the real
   subprocess, so the subprocess path stays covered.
4. **PBKDF2 rounds lowered to 1000 in tests**, except tests marked `production_password_rounds`. New
   `tests/services/test_password.py` pins the production count (240000) and that verify reads the count from the hash.
5. **Lock stall fixed**: `_add_printer` commits instead of flushing (mutation-checked: flush ⇒ 5.46s, commit ⇒ 0.45s);
   the test now also asserts the recorded `last_error`.
6. **`test_full_backup`**: stepped fake clock instead of `sleep`.
7. **`test_tests_assert_something._scan` cached** (it rescanned the whole tree per parametrized case).
8. **Redundant autouse `_restore_spoolman_mock`** removed from four modules (root conftest restores a superset).
9. **Shared helpers moved out of test modules** into `tests/queue_helpers.py`, `queue_world.py`, `laminus_sidecar.py`,
   `api_clients.py`, `project_scenarios.py`, `project_files.py`, `slice_save_env.py`. Cross-test-module imports 100 → 23.
10. **Parametrized near-identical tests** (abstract client file-id rejection, Elegoo/Bambu idle/printing, fan controls,
    settings secret fields, job reorder, slicer thumbnail fallback/no-op). Every original case and assertion is kept;
    a few cases merged into one tuple assertion (`(is_idle, is_printing) == (...)`), which asserts more, not less.
11. **Frontend**: `// @vitest-environment node` on 25 DOM-free test files (their code under test touches no
    `window`/`document`/`navigator`/`localStorage`). Small win (~15s CPU).

## Deliberately not done

- **API-route test setup → direct DB rows** (~80s CPU): the cost is the real route code (registry sync, ownership checks,
  webhook dispatch). Seeding rows directly would drop that incidental protection.
- `test_every_migration_up_twice_is_a_noop` (inherently runs the chain), virtual-printer simulated ticks (flake risk),
  discovery /16 sweep, remaining 23 cross-imports and small helper duplicates.

## Verification

- Backend `pytest -ra -n 4 --cov`: 5691 passed, 3 skipped, coverage 93.95% (floor 92). The per-file collected-test
  diff against the base shows only the merged cases above and the new tests. `ruff check .` clean.
- Frontend `npm run test:cov`: 2031 passed, floors met; `npm run lint`: 0 errors.
- Wall time, no coverage, 4 workers: 137s → ~116s; setup phase 108s → 55s CPU.
