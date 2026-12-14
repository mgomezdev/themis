# Frontend Review Guide

Checklist for reviewing a frontend change (or the frontend half of a cross-cutting one) before it's
considered done. Read `frontend.md` and `styling.md` first if you haven't — this doc assumes that
context and doesn't repeat it. These are systemic gotchas specific to this codebase's shape, not
generic advice.

## 1. Contract fidelity with the backend

Response types are generated: backend `response_model` -> `openapi.json` -> `npm run gen:api` -> `src/api/schema.gen.ts`
(a test fails while it is stale); `src/api/*.ts` alias them (`Schemas['XOut']`), so a renamed field fails `tsc -b`. Check that
a new/changed type aliases the generated one rather than re-declaring it, and that `Refine` overrides (free-form `unknown`
fields, plain-`string` enums) are narrow and honest. Still hand-synced: `api/apiKeys.ts`'s `SCOPES` (mirrors `app/auth.py`),
`Sidebar.tsx`'s `settingsSubItems` (mirrors `SettingsScreen.tsx`'s own nav), plugin-owned schemas
(`uiSchema.ts`, the Laminus catalog passthrough). `/ws` frames are generated (`WsMessage`, via `parseWsMessage` in `src/api/wsMessages.ts`, which returns null for a malformed envelope): read them through it, not with a local `{ type, data }` cast. Requests go through `api.GET/POST/...` (`src/api/client.ts`, openapi-fetch typed by
`schema.request.gen.ts`): a new call should use it, so path, params and body are checked by `tsc -b`; a body type is an alias of
`RequestSchemas['XIn']`, not a copy. Calls left on `apiFetch`/`uploadForm` (multipart, blob, plugin-named routes) are checked by
`src/api/contract.test.ts` (URL/method exists in `openapi.json`); the typed client cannot see excess properties on a non-literal body.

When a screen or hook reads a field from an API response, grep the backend route that actually returns
it and confirm the key matches byte-for-byte — don't trust a plan or a negotiated contract, verify it
fresh. If you touch a Settings sub-page or anything scope-related, check the two hand-synced spots
above for drift too.

## 2. Filament identity

Multiple distinct "filament ID" spaces exist across the stack — a Spoolman filament (catalog spec) ID,
a Spoolman spool (physical instance) ID, an OrcaSlicer filament preset name, a Bambu AMS tray code, and
the eligibility "ask" (type/color) are all different things that happen to live near each other in the
data model. When a component reads or writes anything filament-related, confirm which one it actually
has rather than assuming from the field name alone — see `backend-review.md` §1 for the full inventory.

A slot's spool binding is a **provider-namespaced string pair** (`{provider, spool_ref}`); it is only meaningful to the provider that
issued it: never match a slot's ref against the active provider's spools without checking the provider (`activeSlotRef`). A job's
filament ask is **not** a reference: it is the tuple (`filament_manufacturer/type/subtype/color`, `lib/filamentAsk.ts`); picking an
inventory material only fills those four fields. Never send `material_*` / `filament_id` from new code. UI code branches on capabilities (`useInventory().has(...)`), never on a plugin id —
`src/inventoryGuard.test.ts` enforces it.

## 3. State fidelity when loading saved config

When a `useEffect` loads a saved config from the API into local form state, load it as-is. Don't
silently substitute a "nicer" default for an empty array, `null`, or `false` the backend returns on
purpose — that misrepresents what's actually saved, and an unmodified Save afterward would silently
overwrite the real value with the substituted default. If the backend has a genuine "not configured"
state, it should be distinguishable in the response from a real, deliberately-empty saved value; don't
collapse both to the same UI default.

When an editable input mirrors a prop ("the server wins" on refresh), don't copy the prop in with
`useEffect(() => setX(prop), [prop])`: that effect also runs on mount, possibly a task after the row
first paints, and overwrites anything typed in between (BIZ-408). Reset the state while rendering when the
prop's identity changes — `useSaved` in `components/PrintGroupsCard.tsx` is the pattern.

## 4. Type safety — real build, not `tsc --noEmit`

`npx tsc --noEmit` checks nothing here (root `tsconfig.json` is references-only). Use `npm run build`
(`tsc -b && vite build`) or `npx tsc -b`. TS strict + `noUnusedLocals`/`noUnusedParameters` — an unused
import fails the build, not just a lint warning.

## 5. Reuse before adding a new pattern

The settings pages (`screens/settings/*Page.tsx`; `SettingsScreen.tsx` is only the nav shell) already solve common shapes: a
save-button-with-"Saved"-pill flow, an event-checkbox list, a per-item test button. Before hand-rolling
a new version of any of these, check whether the existing one can be reused or lightly generalized
(e.g. take a list as a prop instead of hardcoding it) rather than copy-pasting the shape again — same
for `api/*.ts` fetch-wrapper patterns.

## 6. Test doubles must match the real backend shape

A mock encoding what you *think* the API returns, written from the same mental model as the code under
test, will pass even when both are wrong in the same way. When mocking a backend response, prefer
copying the actual shape from the backend route/model or an existing correct fixture over hand-typing
one from memory.

## 7. Styling/UX conventions

No CSS framework — compose from `app.css` tokens and the shared `components/ui.tsx` primitives
(`Card`, `StatusPill`, `Progress`, ...). See `styling.md` for the full vocabulary and the `StatusKey`→
pill-tone mapping. A new styled status needs an entry there, not an ad-hoc inline color.
`src/styleTokens.test.ts` fails on an undefined `var(--token)`, a `var(--token, #hex)` fallback, and a new colour
literal in component code; a diff that raises its `LITERAL_BUDGET` needs the same scrutiny as a lowered coverage floor.

## 8. Tests

The test suite is part of the diff under review, including a test-only one. A green run is necessary, not
sufficient — check that each test could fail:

- **Falsifiable.** TDD: a test that failed for the right reason before the fix, for every behavior change. If
  the diff doesn't show it, mutate the changed line and confirm a test goes red. Assert what the user sees or
  what was sent (`api.to('POST', url)` bodies, rendered text/roles), not just "rendered without throwing".
- **API doubles.** `src/test/fetchStub.ts` (`stubFetch` + `Reply`) for API-level tests; shapes copied from the
  real backend route/model (§6). If a screen consumes a new/changed field, regenerate the types
  and check `e2e/mock-api.ts`'s canned data too — a separate fixture source that drifts independently.
  `contract.test.ts` only scans the untyped calls in `src/api`, so grep both sides for anything not typed from `schema.gen.ts`.
- **Timers and effects.** Don't fake `setInterval`/`setTimeout` around Testing Library `waitFor` (it hangs or
  never polls) — spy on them and fire the captured callback. Flush passive effects
  (`await act(async () => {})`) before firing window key events. `fetchStub` never unstubs: call
  `vi.unstubAllGlobals()` in `afterEach`.
- **Ratchets.** `vitest.config.ts` thresholds only go up. A diff that lowers one, adds `.skip`/`.todo`, or
  deletes a test without a replacement needs a stated reason in the PR.
- **Run it.** Author: `npm run build` (`tsc -b`) clean, `npm run test:cov` green (as CI does), and
  `npm run test:e2e` when a screen or `e2e/mock-api.ts` changed, before calling anything done — that is what
  the marker's `checks` attests. Reviewer: don't re-run everything; run the tests you're judging, and mutate
  the code they cover to see them go red.
