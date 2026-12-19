# UX top nine (impeccable follow-up) — 2026-12-19

Follow-up to `docs/ui-review-2026-06-05-impeccable.md`: the three highest-value changes each for aesthetics,
functionality and maintainability, chosen from a source read plus screenshots of a mock-printer instance.
Frontend only; no API or schema change.

## Aesthetics

- **A1 Calm nav.** `.nav-item` idle = `--text-3`, no underline, sentence case; hover `--text-1`; active keeps the
  accent tint. Cyan (`--info`) goes back to meaning data/links.
- **A2 One primary per screen.** Drop the glow under `.btn.primary`, the progress-bar glow and its 3-stop gradient
  (flat fill). Filter chips stop using the primary yellow when active (outlined accent instead). The duplicate
  in-page "New job" goes (topbar has it, also on mobile).
- **A3 Status once + type scale.** Fleet tile: no second status pill on the camera overlay when the header already
  shows it. Footer Laminus bubble removed (the sidebar shows it). `--fs-*` type tokens + `.fs-*` classes;
  new/touched code uses them. "1 printers" pluralised.

## Functionality

- **F1 Queue matches the printer.** A `printing`/`paused` job whose assigned printer is idle and
  `awaiting_plate_clear` renders as `clear_plate` ("Clear plate", warn) with the Fleet `ReadyForWorkButton`
  inline, not "Printing" with an empty bar. A "Plates to clear" strip at the top of the queue lists every printer
  awaiting a clear (completed jobs leave the queue list, so without it the queue never says a printer is waiting).
- **F2 No dead controls.** Topbar "Resync" (queue, fleet) calls `requestResync()`, which refetches every live
  resource. Fleet "Sync now" and the Files topbar "Upload" (no handler; the in-page one works) removed. Queue
  "Sort" becomes a working select: queue order / shortest first / longest first / newest.
- **F3 Empty ≠ down.** Queue, Fleet, Orders, Files and Projects show loading, empty, and a load-error notice with
  Retry, from the resource status.

## Maintainability

- **M1 One data hook.** `api/resource.ts` `useResource(load, deps)` → `{ data, setData, status, error, refetch }`,
  aborting stale responses and listening to the resync bus. The list hooks (`useQueue`, `useFleetRaw`, `useOrders`,
  `useFiles`, `useProjects`, `useMaintenanceItems/Status`, `useQueueConfig`, `useAlarmFeed`,
  `useFleetVendorModels`) are rebuilt on it, keeping their return shapes and adding `status`/`error`.
- **M2 Primitives + ratchet.** `SectionHeader` gains a `level` and `PageHeader` delegates to it (one header);
  `ConfirmButton` (inline two-step) replaces `window.confirm` call sites; `styleTokens.test.ts` gets budgets for
  inline `style={{` and `window.confirm` that only go down.
- **M3 Split.** Every route except Queue loads with `React.lazy` behind one `Suspense`. `JobDetailScreen` is split
  into `screens/jobDetail/*` parts.

## Tests

`resource.test.ts` (status transitions, error, stale-response, resync); queue clear-plate + plates strip + sort;
fleet/queue load-error Retry; nav/topbar resync; the ratchet itself; existing suites updated where markup moved.
