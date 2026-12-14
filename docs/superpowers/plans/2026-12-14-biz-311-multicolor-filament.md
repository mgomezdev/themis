# BIZ-311: gradient and multicolor filament matching

**Goal:** let a filament color be more than one hex value (multi-extrusion, gradients, text labels) without changing any column, API
field or the single-hex path. The rules go into the filament matching spec
(`docs/superpowers/specs/2026-10-19-filament-matching-design.md`, new section "Color").

## Decision: one color text, four kinds

`color` stays one string everywhere: job asks (`filament_color`), slots (`color`), inventory materials (`color_hex`). Its text is
read as one of four kinds:

| Kind | Written as | Example | Meaning |
|---|---|---|---|
| single | one hex | `#FF0000` | today's color |
| multi | hexes joined by `,` | `#FF0000,#0000FF` | coaxial / multi-extrusion: the colors run side by side along the strand (Spoolman `multi_color_direction=coaxial`) |
| gradient | hexes joined by `>` | `#FF0000>#FFFF00>#0000FF` | longitudinal: the color changes along the length, in this order (Spoolman `longitudinal`) |
| text | anything else | `Rainbow`, `Silk gold-silver` | a named color with no hex |

Hex = optional `#` then 3, 6 or 8 hex digits. Spaces around separators are ignored. A list with a part that is not hex is text.
One hex with a separator and nothing else (`#FF0000,`) is single.

**Why a text format, not new fields:** the color already travels as one string through the inventory contract, slots, asks, the
tuple, snapshots and the UI. A format keeps every column and API field, needs no migration, and old single-hex data is unchanged.
It matches Spoolman's own model (comma list + direction).

## Matching

The color part of an ask is satisfied when the slot's color has **the same kind and the same key**:

* single: equal hex (unchanged: `#` and case ignored).
* multi: the same set of hexes. Order and repeats don't matter (`#F00,#00F` = `#00F,#F00`).
* gradient: the same hexes in the same order. The reverse is a different filament: the order is a property of the spool.
* text: equal after case-folding and collapsing whitespace (`Silk  Gold` = `silk gold`).

Different kinds never match. A multi or gradient ask against a single-hex slot fails, and so does the reverse. A single printer
slot can't express "red and blue", and Themis doesn't guess. The reason text names both colors as written, so the operator sees
"slot #FF0000, job asks #FF0000,#0000FF".

The same key is used for slot↔spool conflicts and for snapshot keys. Hex digits keep their length: `#F00` ≠ `#FF0000`, as today.

## Where it lands

Backend:
* `app/services/filament_color.py` (new): `parse(text) -> Color(kind, hexes, label)`, `key(text) -> str | None`, `describe(text)`.
* `filament_tuple.norm_color` becomes the key (single hex keeps today's key, so single-hex comparisons are unchanged). `describe` and
  `filament_matching._slot_text` render through `filament_color.describe` (single → `#RRGGBB`, multi → `#RR..,#..`, gradient → `#..>#..`,
  text → as written).
* Spoolman provider: `color_hex` becomes `multi_color_hexes` joined by `,` (coaxial) or `>` (longitudinal) when Spoolman has them. Otherwise it is `color_hex`, as today.
* Local inventory: the `color_hex` field takes any color text (it was a 6-digit hex pattern); hex kinds are normalised, a name is kept as written. The create/edit form gains the format hint.
* Generated 3MF file names: the color part is reduced to letters and digits (no `,` `>` `#` in a file name).

Frontend:
* `src/lib/filamentColor.ts` (new): the same parse and key, as a mirror of the backend. `normColor` becomes the key, so `slotSatisfies` follows.
* `Swatch` renders a multi as hard-stop stripes (`linear-gradient` with hard stops), a gradient as a smooth `linear-gradient`, and text as
  a neutral swatch with the label in its `title`.
* The ask editor's color picker is shown for a single hex. A multi, gradient or text ask shows its text in an input, with "any color"
  still available.

Shared corpus: `contracts/filament-color-cases.json`, checked by `test_filament_color.py` and `filamentColor.test.ts`:
`{text, kind, key}` for parsing and `{ask, slot, match}` for matching, so the two implementations can't drift.

## Not in this change

* Printers that report multicolor trays (Bambu `cols`): a slot only gets a multi color when an operator sets it or binds a spool.
  Follow-up.
* Tolerance matching for near-miss hexes (out of scope per the issue).

## Tests (each must fail with the rule broken)

* Corpus cases for every kind, and every cross-kind pair (no match).
* Single-hex regression: every existing `filament_tuple`/`filament_matching` test unchanged and green.
* Spoolman: coaxial and longitudinal `multi_color_hexes` → `,` and `>`; no multi → `color_hex`.
* Frontend: the swatch style per kind; `slotSatisfies` with multi, gradient and text; the ask editor keeps a multi text.
