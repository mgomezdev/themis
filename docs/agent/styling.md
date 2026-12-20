# Styling Reference

How Themis is styled. **There is no CSS framework** — no Tailwind, CSS-modules, styled-components, or
Sass. Styling is a single global stylesheet of design tokens + hand-written utility/component classes,
applied via `className` strings, with `style={{ '--token' }}`/inline `style` for one-offs. Match this —
don't introduce a framework or per-component CSS files.

- **The stylesheet**: `frontend/src/styles/app.css`. Imported once (via `main.tsx`/`App`).
- **The guard**: `frontend/src/styleTokens.test.ts` fails on a `var(--token)` that `app.css` does not define, on a
  `var(--token, #hex)` fallback, and on a new hex / `rgba()` / `oklch()` literal in component code (a ratchet: `LITERAL_BUDGET` only goes down). It does not
  see named colours (`'white'`) or the files listed in its `PALETTE_FILES`.
- **Shared styled components**: `frontend/src/components/ui.tsx`. Use these before writing new markup.

## Design tokens (CSS variables, `:root` in app.css)

Everything references tokens — never hard-code a hex/px when a token exists.

| Group | Tokens | Notes |
|---|---|---|
| Backgrounds | `--bg-0`…`--bg-2` | 0 = page / recessed wells / inputs, 1 = panels / sidebar / topbar / modals, 2 = hover / chips / raised. Three steps ~5 ΔE apart — don't add an in-between step, it vanishes on near-black |
| Borders | `--border-1`…`--border-3` | low→high contrast |
| Text | `--text-1`, `--text-3`, `--text-4` | primary / muted / chrome labels (all ≥4.5:1). There is no `--text-2` |
| Accent | `--accent`, `--accent-hi`, `--accent-lo`, `--accent-tint` (10%, fills/selected), `--accent-glow` (25%, rings/glow) | chrome yellow; tint/glow derive from `--accent` |
| Status | `--ok`/`--warn`/`--err`/`--idle`/`--info` | drive `.pill`, `.progress`, `.notice`. No stored tints: a tinted box is **classes** — `tone-err tint` (see *Tinting by status* below). `--info` is also the link colour |
| Overlay | `--scrim` | modal backdrop, and the dark plate behind text laid over a camera feed |
| Type | `--font-sans` (IBM Plex Sans), `--font-mono` (IBM Plex Mono) | base body 13.5px |
| Type scale | `--fs-xs` 11, `--fs-sm` 12, `--fs-base` 13.5, `--fs-md` 15, `--fs-lg` 17, `--fs-xl` 20, `--fs-display` 22 (+ `.fs-*` classes) | use these, not a literal `fontSize` (ratcheted, see *Ratchets*) |
| Spacing | `--pad-1`…`--pad-6`, `--row-h`, `--card-pad`, `--gap-stack` | **density-dependent** (see below) |
| Radii | `--r-1` (0), `--r-2` (2px), `--r-3` (4px, max) | the system is square |
| Shadow | `--shadow-2` (elevated/modal) | |
| Sidebar | `--sb-collapsed` (64px), `--sb-expanded` (232px), runtime `--sb-w` | |

### Runtime theming (data-attributes on ancestors, no JS recompute)
- **Density** — `[data-density="dense"|"roomy"]` overrides the spacing tokens (`--pad-*`, `--row-h`,
  `--card-pad`, `--gap-stack`). Default (no attr) is the comfortable middle. `.content[data-density]`
  also adjusts page padding. So size with tokens and a component auto-responds to density.
- **Accent** — no runtime accent themes (the old `data-accent` variants collided with status hues and were
  never wired up). Still use `var(--accent)`, never a literal yellow. A future theme must avoid hues
  20/95/155/196 (err/warn/ok/info).
- **Nav** — `.app[data-nav="collapsed"|"hidden"]` drives `--sb-w` (sidebar width) + hides labels.

## Component & utility class vocabulary (app.css)

Reach for these before inventing classes. Composable via space-separated `className`.

| Class | Purpose |
|---|---|
| `.pill` + tone `.ok/.warn/.err/.info/.idle/.accent` (with `.dot`) | status chip — **use `<StatusPill>`**, don't hand-roll |
| `.progress` (+`.warn`/`.err`/`.lg`, inner `.bar`) | progress bar — **use `<Progress>`** |
| `.btn` (+`.primary`/`.ghost`/`.sm`/`.icon`, inner `.ico`) | buttons; `:disabled` dims it, so new code needs no inline `opacity` (a few older call sites still set one, which wins) |
| `.notice` + tone `.ok/.warn/.err/.info` | inline message box (failed save, warning above a form) |
| `.card` (+`.flat`) | panel surface — **use `<Card>`** |
| `.input`, `.textarea`, `.select`, `.label` | form controls |
| `.tbl` (`th`/`td`, `tr.selected`, hover) | data tables |
| `.video` (+`.live`), `.feed-scene`, `.swatch`(+`.lg`) | camera tile, color swatch |
| `.elig`(+`.on`/`.off`), `.tag-key` | domain bits |
| **Layout/util**: `.app`, `.main`, `.sidebar`, `.topbar`, `.content`, `.screen-grid`, `.layout-main-sidebar` | shells |
| `.row`(+`.between`), `.col`, `.divider` | flex helpers |
| `.muted`, `.tiny`, `.small`, `.mono`, `.num` | text helpers (`.num` = tabular mono figures) |
| `.gap-1`…`.gap-6`, `.wrap`, `.grow`, `.min-0`, `.shrink-0`, `.w-full`, `.nowrap`, `.text-right`, `.text-err`/`.text-warn`/`.text-ok`, `.fw-500`/`.fw-600` | one-property helpers (end of `app.css`). Use these, not `style={{ flex: 1 }}` / `style={{ color: 'var(--err)' }}`. `.row` already centres its items: don't add `alignItems: 'center'` |

## Shared components (`components/ui.tsx`) — prefer these over raw markup

`StatusPill({status, label?})`, `Progress({value, tone?, large?})`, `Swatch({color, large?})`,
`MaterialChip({material, color})`, `VideoTile({..., statusPill?})` (`statusPill={false}` where the card already shows
the status), `Card(...HTMLAttributes)`, `PrinterBadge({printerId})`, `EligibilityChips({ids})`,
`SectionHeader({title, sub?, actions?, level?: 'section'|'page'})` — the one header (`settingsUi.tsx` `PageHeader` is it
at page level), `Empty({title, sub?, icon})`, `Kv({k, v})`. Icons: `components/icons.tsx` (`Icons.*`).

- **Load states**: a list screen shows `<LoadError what onRetry error>` when its resource (`api/resource.ts`) is in
  `error`, and wraps its empty state in `<ListState status what empty>` (loading line → nothing on error → the empty
  node once the server answered). Never let a failed fetch render as "Nothing here".
- **`ConfirmButton({prompt, confirmLabel?, onConfirm, ...})`**: destructive actions confirm in place (prompt + confirm /
  Keep, Escape keeps, focus returns), not with `window.confirm`.
- **`ResyncButton`**: topbar Resync; calls `requestResync()`, which refetches every mounted `useResource`.
- **Toggles**: `settingsUi.tsx` `Toggle` for an on/off switch; don't hand-roll a `role="switch"` button.
- **Buttons**: one filled `.btn.primary` per screen (its main action); filter chips are `.btn.sm.chip` with
  `aria-pressed`, never `primary`. No glows: primary and progress are flat fills.

## Ratchets (`src/uiRatchet.test.ts`)

Budgets that only go down: inline `style={{` blocks, literal `fontSize: N`, native `window.confirm(`. Removing some
fails the "tight" test once you are 5 under: lower the budget to the new count. Never raise one.

## Status → visual mapping (the `StatusKey` ↔ pill-tone bridge)

`StatusPill` (`ui.tsx`) maps a `StatusKey` to a `.pill` tone class + label via an internal `map`. Current
keys (`data/types.ts`): `printing→info, queued/waiting/offline→idle, claiming/slicing/uploading→info,
paused/hold/partial→warn, error→err, idle/ready/complete→ok, in_progress→info`.
- `StatusKey` (`data/types.ts`) is the **styled** status set. Job statuses (`backend.md`) can exceed it
  (`blocked`, `failed`, `cancelled`, `uploading`) → cast `as StatusKey`/`as never` at the call site; an
  unmapped status falls through to `['idle', status]` (grey pill, raw text). **If you add a job/order
  status that should render styled, add it to `StatusKey` AND the `StatusPill` map** — otherwise it
  shows up as a grey pill with the raw key.

## Tinting by status

Anything tinted by a status colour is built from **tone helper classes** (end of `app.css`), not a hand-written `color-mix()`
(`styleTokens.test.ts` fails on one in component code). Pick a tone, then what to draw with it:

| Class | Does |
|---|---|
| `tone-ok` / `tone-warn` / `tone-err` / `tone-info` / `tone-idle` / `tone-accent` | sets `--tone` (inherited, so a child can use `tone-text` with no tone class of its own) |
| `tint-bg` · `edge` / `edge-top` / `edge-bottom` · `tint` | the fill · the 1px outline (all sides / one side) · both |
| `tone-text` | the tone as the text colour |
| `tone-solid` | a solid label with white text (laid over a thumbnail) |
| `edge-strong` · `ring` | a flagged card's border and inner ring |

```tsx
<div className="tone-err tint tone-text" role="alert">Couldn't save</div>        {/* or <div className="notice err"> */}
<div className={`tint ${failed ? 'tone-err' : 'tone-warn'}`}>…</div>             {/* a computed tone: just the class word */}
```

Strength is two variables in `:root`, `--tint` (12%) and `--edge` (30%); `.pill`, `.notice`, `.count.tone-*` and the helpers all
read them, so every tinted box matches and one edit restyles them all. For a recurring shape (a boxed message), prefer a
component class like `.notice` over repeating `tone-err tint` plus padding inline. A tone helper beats earlier single-class
rules (`.card` borders) because the helpers come last in the file; inline `style` still beats them, so don't set the same
property inline.

## Responsive / touch (BIZ-156)

- One breakpoint does the work: `@media (max-width: 1024px)` in `app.css` swaps the sidebar for the bottom
  bar (`BottomNav` in `App.tsx`; destinations without a slot live in its **More** sheet, `MORE_NAV_ITEMS`),
  enforces ≥44px `.btn`/inputs/`.settings-tab`/`.layout-toggle` targets, and stacks `.fleet-expanded` and the
  open-job panel (`.queue-grid[data-selected]`). Inline `gridTemplateColumns` can't be overridden by a media
  query — put multi-column layouts in a class (see `.fleet-expanded`, `.queue-grid`).
- Use `minmax(0, 1fr)`, never bare `1fr`, for a grid track holding wide content (a bare `1fr` can't shrink
  below its min-content and widens the whole page — the original Queue bug). Use `.row.wrap` for toolbars.
- `useMediaQuery(query)` (`components/useMediaQuery.ts`) for JS-level switches (Fleet hides the 7-column Rows
  layout at ≤768px). `e2e/responsive.spec.ts` asserts no sideways scroll + 44px targets at 375/768/1024px.
- PWA: `public/manifest.webmanifest` + `public/icons/*` (copied to `dist/`, served by `register_spa`), linked
  from `index.html`. No service worker (installable for home-screen launch; no offline mode).

## Recipes

- **Style a new element** → compose existing utility/component classes + tokens; only add a new class in
  `app.css` if nothing fits. Use `<Card>`, `<StatusPill>`, `<Progress>`, `.btn`, `.row/.col/.gap-*`.
- **Colours that are data, not chrome** (material palette, group colours, the unknown-filament swatch `UNKNOWN_COLOR` /
  `NEW_SLOT_COLOR` in `data/helpers.ts`) live in the files listed in `PALETTE_FILES` in `styleTokens.test.ts`; import the
  constant, don't retype the hex.
- **Add a token** → define in `:root` in `app.css`; if it should react to density, add the override under
  the matching `[data-density]` block too. Don't add a colour within ~2 ΔE (OKLab) of an existing one, and
  never store a tint as a token: it is `tone-*` + `tint` (below).
- **Add a styled status** → extend `StatusKey` (`data/types.ts`) + the `StatusPill` `map` (`ui.tsx`);
  pick an existing tone (`ok/warn/err/info/idle`; `.pill.accent` is for non-status chips only).

## Gotchas

- No framework → no utility-class autocomplete/purge; class names are the ones in `app.css`, that's it. `styleTokens.test.ts` fails on a
  `className` word that `app.css` does not define (it reads `className="…"` and the fixed words of a template literal; a
  class chosen in an expression, `className={on ? 'a' : 'b'}`, is not checked).
- One global stylesheet → class names are global; prefix domain-specific classes to avoid collisions.
- Build/type-check is still `npm run build` (`tsc -b`); CSS isn't type-checked — a typo'd class name
  and a typo'd `var(--token)` used to no-op silently; `styleTokens.test.ts` now catches both.
