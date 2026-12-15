# BIZ-277: multi-tool Klipper printers: reported filament and tool mapping

## Where develop already is

BIZ-391 (printer plugin ownership, live topology) already covers half of the issue for the generic Moonraker plugin
(`app/plugins/moonraker/client.py`):

* **Slice-time tool mapping.** `MoonrakerClient` has `SlotTools`. `slice_tool_mapping` is on, and `slice_tool_for_position` maps the
  matched slot to the slicer tool. The rewrite is the slicing provider's job, as for the U1, so no vendor is baked in.
* **User-declared slots.** `refresh_topology` reads Klipper's real extruders from `configfile` (unclamped) and takes the user's
  `positions` (one per slot, each with its filament). More than one position requires `gcode_macro T0..Tn` in Klipper's config,
  so a job routed to slot `n` has a real `Tn` to call.

Snapmaker behavior is unchanged by everything below.

## What this change adds

### 1. Reported per-tool filament from an MMU (Happy Hare)

Klipper has no standard per-tool filament object. The de-facto one is Happy Hare's `mmu` printer object, which Mainsail, Fluidd and
KlipperScreen read. Its `get_status` (`extras/mmu/mmu_gate_maps.py`) exposes these fields:

| Field | Meaning |
|---|---|
| `ttg_map[tool]` | the gate that tool `T<tool>` feeds from (`-1` unknown, `-2` bypass) |
| `gate_status[gate]` | `-1` unknown, `0` empty, `1` available, `2` available from buffer |
| `gate_material[gate]`, `gate_vendor[gate]`, `gate_filament_name[gate]` | free text |
| `gate_color[gate]` | `RRGGBB` / `RRGGBBAA` hex without `#`, a W3C color name, or `""` |

When the printer reports `mmu`, the generic plugin uses it instead of declared positions:

* **One position per tool.** Position `i` is `T<i>`, for `i` in `range(len(ttg_map))`. This is the slicer's tool index, so
  `slice_tool_for_position` stays correct.
* **Filament.** It comes from gate `ttg_map[i]`:
  * Empty when the gate is unknown or bypass, or its status is `0`.
  * Otherwise:
    * `type` and `subtype` come from `split_type(gate_material)`.
    * `manufacturer` comes from `gate_vendor`, except that blank, `Generic` and `NONE` mean unknown.
    * `color`: a hex gives `#RRGGBB`, with the alpha dropped. A name is kept as written (a text color, see BIZ-311). A blank stays
      unknown.
  * `reported: true`: hardware wins, as for the AMS and the U1.
  * An unknown status (`-1`) with a material still counts as loaded. Happy Hare keeps the gate's last known filament.
* **Live updates.** The plugin subscribes to `mmu`. It recomputes the slots whenever a frame changes one of the fields above, and
  pushes them through the existing `_on_filament_change` path (it persists `loaded_filaments`). Then it asks for a topology refresh,
  as a U1 `print_task_config` change does. Other `mmu` fields change constantly during a print (`action`, `filament_pos`, …), so they
  trigger nothing.
* **Macros.** The `T0..Tn` macro check still applies. Happy Hare generates `[gcode_macro T<n>]` for every tool
  (`config/base/mmu_macro_vars.cfg`).
* **Where the code lives.** The parsing is a pure function, `plugins/_protocols/moonraker/mmu.py:positions_from_mmu(status)`. It
  sits in the shared protocol package so a vendor plugin on Moonraker can reuse it. Only the generic plugin turns it on.

A printer without `mmu` behaves exactly as it does today, with user-declared positions.

### 2. Toolhead count: no silent clamp

`connection_config.toolheads` is only the count before the first refresh: which `extruder*` objects to subscribe to. After a refresh,
Klipper's `configfile` wins, and it is not clamped.

The silent `min(n, 8)` clamp in `extruder_names` now logs a warning that names the declared and the used count. The connection field's
help text says the same: "up to 8 before connecting; the extruders in Klipper's config win once connected". The registry's per-model
`toolheads` still pre-fills the field (`connection_fields_for`); it is unchanged.

## Not in this change

* Other MMU/toolchanger stacks (AFC / Box Turtle `AFC_lane`, klipper-toolchanger) each need their own object reader behind the same
  pure-function shape. They are follow-ups.
* Writing filament back to the MMU (`MMU_GATE_MAP`) from Themis.

## Tests (each must fail with the rule broken)

* `positions_from_mmu`, run on a status shaped like Happy Hare's, covers:
  * a tool mapped to a loaded gate;
  * an empty gate;
  * an unknown or bypass `ttg_map` entry;
  * a remapped tool (`ttg_map = [2, 0, 1]`), which reads the right gate;
  * a hex color with alpha, a named color, and a `Generic` vendor.
* `refresh_topology` with `mmu` in the query gives reported positions, one per tool. Without `mmu` it uses declared positions, as
  before.
* A live frame that changes `gate_color` fires the filament-change callback and a topology change. A frame that only changes
  `action` fires neither.
* The virtual Moonraker serves an `mmu` object. A `protocol_verification` check asserts the `mmu` field shapes against a real
  printer (read-only, skipped without one).
* An `extruder_names` count above 8 logs the warning.
