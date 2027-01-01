"""Provider-namespaced inventory refs and the dual-write normalizer (BIZ-202 §4).

A slot binds to a spool as `slot["inventory"] = {"provider": "<plugin id>", "spool_ref": "<ref>"}` (never `filament_id`: for
Bambu that already means an AMS tray code). A job's ask no longer references a material (it is a filament tuple, see
services/filament_tuple.py); the ref is only for weight deduction. For one release the legacy Spoolman keys (`slot["spoolman_spool_id"]`, `filament_id`)
are still written next to them while the provider is Spoolman, because old frontends, external API clients and AMS reports
keep writing the old keys — so EVERY writer runs through this module:

* `normalize_slots` — `PATCH /printers`, printer create, fleet import (whole-list replace, resolved against the stored slots).
* `preserve_slot_keys` — the AMS report merge keeps every Themis-owned key (not just two named ones).
* `with_spool_color` — a printer reports one hex per slot: a bound multi-colour / gradient spool's colour stands in for a reported hex
  it contains, and the hex itself is kept as `slot["reported_color"]` (BIZ-444).

The legacy key names live here (and in migrations/models) only; BIZ-221 removes the fallbacks."""
from __future__ import annotations

from .. import filament_color
from ..filament_tuple import clean, split_type
from . import provider, read

LEGACY_PROVIDER = "spoolman"
LEGACY_SLOT_KEY = "spoolman_spool_id"
# Slot keys Themis owns: an AMS/vendor report must never wipe them (the vendor client only reports hardware facts).
THEMIS_SLOT_KEYS = ("filament_profile", LEGACY_SLOT_KEY, "inventory")
REPORTED_COLOR_KEY = "reported_color"      # the hex the printer reported, only while the bound spool's colours stand in for it (server-owned)
SPOOL_COLOR_KEY = "spool_color"            # a bound multi-colour / gradient spool's colour as last read from the inventory (server-owned)


def _blank(v: object) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


# --- slot <-> spool binding ----------------------------------------------------------------------------------------------

def slot_inventory(slot: dict | None) -> dict | None:
    """The slot's `inventory` binding if it is well formed, else None."""
    inv = (slot or {}).get("inventory")
    if isinstance(inv, dict) and not _blank(inv.get("provider")) and not _blank(inv.get("spool_ref")):
        return {"provider": str(inv["provider"]), "spool_ref": str(inv["spool_ref"])}
    return None


def slot_spool_ref(slot: dict | None) -> str | None:
    """The spool ref this slot is bound to *for the active provider*, else None (a binding to another provider is never
    applied to the active one). Slots written before the migration/dual-write only carry the legacy Spoolman key."""
    pid = provider.provider_id()
    if not slot or pid is None:
        return None
    inv = slot_inventory(slot)
    if inv is not None:
        return inv["spool_ref"] if inv["provider"] == pid else None
    legacy = slot.get(LEGACY_SLOT_KEY)
    return str(legacy) if not _blank(legacy) and pid == LEGACY_PROVIDER else None


def _slot_tuple_keys(out: dict) -> dict:
    """A slot with a type always has a subtype (a legacy "PLA+" is split with the shared suffix rules; plain = "standard") and a
    `manufacturer` key (None = unknown). A typeless slot (an empty tool placeholder, a bare hand entry) gets no invented subtype."""
    if not clean(out.get("type")):
        return out
    out["type"] = clean(out["type"])
    subtype = clean(out.get("subtype"))
    if not subtype:
        out["type"], subtype = split_type(out["type"])
    out["subtype"] = subtype
    out["manufacturer"] = clean(out.get("manufacturer"))
    return out


# --- a bound spool with several colours (BIZ-444) ----------------------------------------------------------------------------

def _rgb(hex_: str) -> str:
    """RRGGBB of a parsed hex: printers report no alpha, and a 3-digit hex is shorthand."""
    return "".join(c * 2 for c in hex_) if len(hex_) == 3 else hex_[:6]


def _several(color: object) -> bool:
    parsed = filament_color.parse(color)
    return parsed is not None and parsed.kind in ("multi", "gradient")


def _stands_in(spool_color: str, reported: object) -> bool:
    """Whether `spool_color` (a multi-colour or a gradient) contains the one hex the printer reported."""
    spool, hw = filament_color.parse(spool_color), filament_color.parse(reported)
    return (spool is not None and _several(spool_color) and hw is not None and hw.kind == "single"
            and _rgb(hw.hexes[0]) in {_rgb(h) for h in spool.hexes})


def reported_color(slot: dict) -> object:
    """The colour the printer reported for this slot (a hand-entered slot: its colour)."""
    return slot.get(REPORTED_COLOR_KEY) or slot.get("color")


async def spool_colors(slots: list[dict] | None) -> dict[str, str | None]:
    """`{spool ref: colour, None = it has none}` of the active provider's spools, for `with_spool_color`; a ref that is not in it is
    unknown. Empty without a bound slot (the provider is not asked) or when the inventory cannot be read. It may call the provider: await it before changing anything in a session."""
    if not any(isinstance(s, dict) and slot_spool_ref(s) is not None for s in slots or []):
        return {}
    return {s.ref: s.material.color_hex if s.material else None for s in await read.spools() or []}


def _bound_color(slot: dict, previous: dict | None, colors: dict[str, str | None]) -> str | None:
    """The colour of the spool bound to `slot`. When the inventory can't tell (unreachable, switched off, the spool archived) the
    colours last read for the same binding hold, whatever was reported since: a red/gold spool must not turn into a red one."""
    ref = slot_spool_ref(slot)
    if ref is not None and ref in colors:
        return colors[ref]
    if previous and slot_inventory(slot) is not None and slot_inventory(slot) == slot_inventory(previous):
        return previous.get(SPOOL_COLOR_KEY)
    return None


def with_spool_color(slot: dict, colors: dict[str, str | None], previous: dict | None = None) -> dict:
    """A hardware-reported slot (`color` = the reported hex) as it is stored: the bound spool's colours when that hex is one of them,
    else the hex, which then conflicts with the spool. Any other slot is returned as it is. `previous` = the stored slot."""
    out = {k: v for k, v in slot.items() if k not in (REPORTED_COLOR_KEY, SPOOL_COLOR_KEY)}
    bound = _bound_color(slot, previous, colors)
    if not slot.get("reported") or not bound or not _several(bound):
        return out
    out[SPOOL_COLOR_KEY] = bound
    if _stands_in(bound, slot.get("color")):
        out[REPORTED_COLOR_KEY], out["color"] = slot["color"], bound
    return out


def _edited_color(out: dict, previous: dict, colors: dict[str, str | None]) -> object:
    """The reported hex behind a client's edit of a reported slot. The client's own colour counts only when it changed it to
    something that is not the bound spool's: it otherwise echoes the stored colour, a stale read of it, or the picked spool's."""
    hw = reported_color(previous)
    sent = filament_color.key(out.get("color"))
    bound = _bound_color(out, previous, colors)
    if sent == filament_color.key(previous.get("color")) or (bound and _stands_in(bound, hw)):
        return hw
    if hw and _several(bound) and sent == filament_color.key(bound):
        return hw                                   # the picked spool lacks the reported hex: show the conflict now, not at the next report
    return out.get("color")


def normalize_slot(slot: dict, previous: dict | None = None, colors: dict[str, str | None] | None = None) -> dict:
    """One slot as it will be stored: `inventory` and the legacy key agree. Conflicts resolve by *what changed* relative to
    the stored slot: an edited `inventory` wins (new client); otherwise an edited legacy key wins (old client, which also
    echoes the stale `inventory` it read); otherwise nothing changed and the stored binding is kept.
    `colors` = `spool_colors` of the slots, for a reported slot's colour."""
    out = _slot_tuple_keys(dict(slot))
    out.pop("reported", None)                       # hardware-owned: a client can neither claim nor clear it (only the telemetry merge sets it)
    if previous and previous.get("reported"):
        out["reported"] = True                      # a client edit must not turn a reported slot into a hand-entered one
    out.pop("named_subtypes", None)                 # likewise hardware-owned
    if previous and "named_subtypes" in previous:
        out["named_subtypes"] = previous["named_subtypes"]
    prev_inv = slot_inventory(previous)
    prev_legacy = (previous or {}).get(LEGACY_SLOT_KEY)
    legacy = slot.get(LEGACY_SLOT_KEY)
    legacy_set = not _blank(legacy)
    has_inventory_key = "inventory" in slot
    inv = slot_inventory(slot)

    inventory_changed = has_inventory_key and inv != prev_inv
    legacy_changed = str(legacy if legacy_set else "") != str(prev_legacy if not _blank(prev_legacy) else "")
    if inventory_changed:
        chosen = inv
    elif legacy_changed:
        chosen = {"provider": LEGACY_PROVIDER, "spool_ref": str(legacy)} if legacy_set else None
    elif has_inventory_key:
        chosen = inv
    elif prev_inv is not None:
        chosen = prev_inv                                            # an old client cannot see (or have edited) it: keep it
    else:
        chosen = {"provider": LEGACY_PROVIDER, "spool_ref": str(legacy)} if legacy_set else None

    if chosen is None:
        out.pop("inventory", None)
    else:
        out["inventory"] = chosen
    # mirror the legacy key only for the legacy provider
    if chosen is not None and chosen["provider"] == LEGACY_PROVIDER:
        ref = chosen["spool_ref"]
        # keep the type old clients compare against (an int id), unless the caller's own value already matches
        out[LEGACY_SLOT_KEY] = legacy if legacy_set and str(legacy) == ref else (int(ref) if ref.isdigit() else ref)
    elif LEGACY_SLOT_KEY in slot or LEGACY_SLOT_KEY in out:
        out[LEGACY_SLOT_KEY] = None
    out.pop(REPORTED_COLOR_KEY, None)
    out.pop(SPOOL_COLOR_KEY, None)
    if previous and out.get("reported"):
        if "color" in out or "color" in previous:
            out["color"] = _edited_color(out, previous, colors or {})
        out = with_spool_color(out, colors or {}, previous)
    return out


def normalize_slots(new: list[dict] | None, previous: list[dict] | None = None, colors: dict[str, str | None] | None = None) -> list[dict]:
    """`new` as it will be stored, each slot resolved against the stored slot with the same `slot` number (else index)."""
    prev = list(previous or [])
    by_number = {s.get("slot"): s for s in prev if isinstance(s, dict) and s.get("slot") is not None}
    out = []
    for i, slot in enumerate(new or []):
        if not isinstance(slot, dict):
            out.append(slot)
            continue
        before = by_number.get(slot.get("slot")) if slot.get("slot") is not None else (prev[i] if i < len(prev) else None)
        out.append(normalize_slot(slot, before, colors))
    return out


def preserve_slot_keys(previous: dict | None, fresh: dict) -> dict:
    """`fresh` (a vendor report for one slot) plus every Themis-owned key of the stored slot."""
    out = dict(fresh)
    previous = previous or {}
    for key in THEMIS_SLOT_KEYS:
        if key in previous or key != "inventory":          # the two legacy keys are always present (None when unset), as before
            out[key] = previous.get(key)
    return out
