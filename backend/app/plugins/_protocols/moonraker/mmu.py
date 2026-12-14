"""Per-tool filament from a Happy Hare MMU's `mmu` Klipper object (BIZ-277).

Klipper has no standard per-tool filament object; Happy Hare's `mmu` status is the de-facto one (Mainsail, Fluidd and KlipperScreen
read it). Fields used (Happy Hare `extras/mmu/mmu_gate_maps.py` `get_status`):

* `ttg_map[tool]` — the gate tool `T<tool>` feeds from (`-1` unknown, `-2` bypass)
* `gate_status[gate]` — `-1` unknown, `0` empty, `1` available, `2` available from buffer
* `gate_material`, `gate_vendor`, `gate_filament_name` — free text per gate
* `gate_color[gate]` — `RRGGBB` / `RRGGBBAA` hex without `#`, a W3C color name, or `""`

One slot per tool (the slicer's tool index), filled from the gate it maps to. Pure functions over the raw (partial-merged) status;
`protocol_verification/test_moonraker_mmu.py` checks these shapes against a real printer."""
from __future__ import annotations

import re
from typing import Any

from ....services.filament_tuple import canon_subtype, split_type

GATE_EMPTY = 0
# The `mmu` fields that define what is loaded; anything else in the object (`action`, `filament_pos`, …) changes during a print and
# must not count as a filament change.
FILAMENT_FIELDS = ("ttg_map", "gate_status", "gate_material", "gate_vendor", "gate_color", "gate_filament_name")
_HEX = re.compile(r"#?([0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?")
_NO_MAKER = frozenset({"", "NONE", "GENERIC", "UNKNOWN"})


def _at(values: object, i: int) -> object:
    return values[i] if isinstance(values, list) and 0 <= i < len(values) else None


def _text(value: object) -> str:
    return str(value).strip() if value is not None else ""


def _color(value: object) -> str:
    text = _text(value)
    m = _HEX.fullmatch(text)
    return f"#{m.group(1).upper()}" if m else text     # a named color stays text (a text color, BIZ-311)


def _empty(tool: int) -> dict[str, Any]:
    return {"slot": tool, "filament_id": None, "name": "", "manufacturer": None, "type": "", "subtype": None, "color": "", "empty": True}


def filament_view(mmu: dict[str, Any]) -> tuple:
    """The loaded-filament part of an `mmu` status, for change detection."""
    return tuple(repr(mmu.get(k)) for k in FILAMENT_FIELDS)


def trays_from_mmu(mmu: dict[str, Any]) -> list[dict[str, Any]]:
    """One loaded-filament dict per tool (T0..Tn = `ttg_map`'s length). An empty tool stays in the list as a typeless placeholder
    (`empty: True`), so a slot index is a tool index."""
    ttg = mmu.get("ttg_map")
    if not isinstance(ttg, list):
        return []
    out: list[dict[str, Any]] = []
    for tool, gate in enumerate(ttg):
        if not isinstance(gate, int) or gate < 0:          # unknown (-1) / bypass (-2): nothing known to be loaded
            out.append(_empty(tool))
            continue
        material = _text(_at(mmu.get("gate_material"), gate))
        if _at(mmu.get("gate_status"), gate) == GATE_EMPTY or not material:
            out.append(_empty(tool))
            continue
        vendor = _text(_at(mmu.get("gate_vendor"), gate))
        base, sub = split_type(material)
        out.append({
            "slot": tool, "filament_id": None,
            "name": _text(_at(mmu.get("gate_filament_name"), gate)) or " ".join(p for p in (vendor, material) if p),
            "manufacturer": None if vendor.upper() in _NO_MAKER else vendor,
            "type": base, "subtype": canon_subtype(sub),
            "color": _color(_at(mmu.get("gate_color"), gate)),
        })
    return out


def positions_from_mmu(mmu: dict[str, Any]) -> list[dict[str, Any]]:
    """Topology positions (one per tool, hardware-reported) from an `mmu` status."""
    return [{"id": f"T{t['slot']}", "filament": None if t.get("empty") else t, "reported": True} for t in trays_from_mmu(mmu)]
