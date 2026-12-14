"""A filament color's text, read as one of four kinds (spec 2026-10-19-filament-matching-design.md, section Color; BIZ-311).

A color is one string everywhere (an ask's `filament_color`, a slot's `color`, an inventory material's `color_hex`):

* single: one hex (`#FF0000`; `#` optional, 3, 6 or 8 hex digits)
* multi: hexes joined by `,` (coaxial: side by side along the strand), matched as a set
* gradient: hexes joined by `>` (longitudinal: changes along the length), matched in order
* text: anything else (`Rainbow`), matched case-insensitively with whitespace collapsed

Two colors match when their `key`s are equal; different kinds never share a key. The frontend mirror is
`frontend/src/lib/filamentColor.ts`; both are checked against `contracts/filament-color-cases.json`."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal["single", "multi", "gradient", "text"]

_HEX = re.compile(r"[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8}")
_SEPARATORS = {",": "multi", ">": "gradient"}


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
