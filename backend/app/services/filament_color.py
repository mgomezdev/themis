"""A filament color's text, read as one of four kinds (spec 2026-10-19-filament-matching-design.md, section Color; BIZ-311).

A color is one string everywhere (an ask's `filament_color`, a slot's `color`, an inventory material's `color_hex`):

* single: one hex (`#FF0000`; `#` optional, 3, 6 or 8 hex digits)
* multi: hexes joined by `,` (coaxial: side by side along the strand), matched as a set
* gradient: hexes joined by `>` (longitudinal: changes along the length), matched in order
* text: anything else (`Rainbow`), matched case-insensitively with whitespace collapsed

Two colors match when their `key`s are equal; different kinds never share a key. One exception (`matches`): an ask written as a
common color name (`white`, `red`) also matches a single hex of that family, because printers report exact hexes. The frontend mirror is
`frontend/src/lib/filamentColor.ts`; both are checked against `contracts/filament-color-cases.json`."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal["single", "multi", "gradient", "text"]

_HEX = re.compile(r"[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8}")
_SEPARATORS = {",": "multi", ">": "gradient"}
_NAMES = frozenset({"black", "white", "gray", "red", "orange", "yellow", "green", "blue", "purple", "pink", "brown"})
_NAME_ALIASES = {"grey": "gray", "silver": "gray", "violet": "purple"}


@dataclass(frozen=True)
class Color:
    kind: Kind
    hexes: tuple[str, ...]      # lower-case, no `#`, in written order (empty for text)
    label: str                  # the text as written, trimmed


def _hex(part: str) -> str | None:
    m = _HEX.fullmatch(part.strip().lstrip("#"))
    return m.group(0).casefold() if m else None


def parse(value: object) -> Color | None:
    """The color's kind and hexes; None when blank."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    single = _hex(text)
    if single:
        return Color("single", (single,), text)
    used = [sep for sep in _SEPARATORS if sep in text]
    if len(used) == 1:
        parts = [p for p in (s.strip() for s in text.split(used[0])) if p]
        hexes = [_hex(p) for p in parts]
        if parts and all(hexes):
            found = tuple(h for h in hexes if h)
            if len(found) == 1:
                return Color("single", found, text)
            kind: Kind = "multi" if used[0] == "," else "gradient"
            return Color(kind, found, text)
    return Color("text", (), text)


def key(value: object) -> str | None:
    """Comparison key: equal keys = the same color. A single hex keeps the pre-BIZ-311 key (the bare lower-case hex)."""
    c = parse(value)
    if c is None:
        return None
    if c.kind == "single":
        return c.hexes[0]
    if c.kind == "multi":
        return "multi:" + ",".join(sorted(set(c.hexes)))
    if c.kind == "gradient":
        return "gradient:" + ">".join(c.hexes)
    return "text:" + " ".join(c.label.split()).casefold()


def describe(value: object) -> str | None:
    """Human text: hexes upper-cased with `#` in written order (`#FF0000,#0000FF`, `#FF0000>#0000FF`); text as written."""
    c = parse(value)
    if c is None:
        return None
    if c.kind == "text":
        return c.label
    sep = ">" if c.kind == "gradient" else ","
    return sep.join(f"#{h.upper()}" for h in c.hexes)


def _named(value: object) -> str | None:
    """The common color name `value` spells, aliases folded; None for anything else."""
    text = " ".join(str(value or "").split()).casefold()
    name = _NAME_ALIASES.get(text, text)
    return name if name in _NAMES else None


def family(hex_digits: str) -> str:
    """The common color name a hex (lower-case, no `#`; 3, 6 or 8 digits, alpha ignored) reads as."""
    h = "".join(c * 2 for c in hex_digits) if len(hex_digits) == 3 else hex_digits[:6]
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    top, low = max(r, g, b), min(r, g, b)
    light, chroma = (top + low) / 510, (top - low) / 255
    if top <= 51:
        return "black"
    if chroma < 0.12:
        return "white" if light >= 0.85 else "black" if light <= 0.2 else "gray"
    if top == r:
        hue = 60 * ((g - b) / (top - low)) % 360
    elif top == g:
        hue = 60 * ((b - r) / (top - low)) + 120
    else:
        hue = 60 * ((r - g) / (top - low)) + 240
    if hue < 15 or hue >= 345:
        return "pink" if light > 0.7 else "red"
    if hue < 45:
        return "brown" if light <= 0.42 else "orange"
    if hue < 70:
        return "yellow"
    if hue < 170:
        return "green"
    if hue < 250:
        return "blue"
    if hue < 290:
        return "purple"
    if hue < 315:
        return "pink" if light > 0.6 else "purple"
    return "purple" if light < 0.35 else "pink"


def matches(ask: object, slot: object) -> bool:
    """Does a slot color satisfy an ask color? Equal keys, or a color name asked against a slot of that name or family."""
    if key(ask) == key(slot):
        return True
    name, found = _named(ask), parse(slot)
    if name is None or found is None:
        return False
    if found.kind == "single":
        return family(found.hexes[0]) == name
    return found.kind == "text" and _named(found.label) == name
