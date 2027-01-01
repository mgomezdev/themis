"""Which printer slot satisfies a job's filament ask (spec 2026-10-19-filament-matching-design.md).

One matcher for the single ask, every model colour of a multi-material job and pinned tool slots: `evaluate(config, loaded,
conflicts)` answers "can this printer print this config's filament, on which slots, and if not why". Pure and provider-neutral;
the slot tuple is `filament_tuple.slot_tuple(slot)` and nothing here reads a provider, a material ref or a plugin id (the one
async helper, `conflicts_for`, asks the inventory *capability* for the spools bound to the slots)."""
from __future__ import annotations

import logging
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from typing import Any

from . import filament_color
from . import filament_tuple as ft
from .inventory import read as inventory_read, refs as inventory_refs
from ..plugins.capabilities.filament_inventory import InvSpool

logger = logging.getLogger(__name__)


def is_loaded(slot: dict) -> bool:
    """False only for a tool-changer placeholder (`{"empty": True, "type": ""}` keeps list index == tool index for an empty tool).
    A hand-entered slot without a type is still a slot."""
    return not slot.get("empty", False)


# A project's filament numbers (1-based) and tool slots stay within this: filament mappings are indexed by the highest model position.
MAX_MODEL_FILAMENTS = 32


@dataclass(frozen=True)
class SlotUse:
    """One resolved colour: `model_filament` (1-based, None for the single-filament ask) prints from loaded[`slot`]. `identity` is
    what that slot held when a printer claimed the job (tray id, type, colour): slot numbers are list positions, and a vendor that
    lists only occupied trays renumbers them when a tray is emptied, so dispatch checks the identity, not just the index."""
    model_filament: int | None
    slot: int
    identity: dict[str, Any] | None = field(default=None, compare=False)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"model_filament": self.model_filament, "slot": self.slot}
        if self.identity is not None:
            out["identity"] = self.identity
        return out


@dataclass
class Verdict:
    eligible: bool
    plan: list[SlotUse] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    unmatched_filaments: list[int] = field(default_factory=list)


def config_ask(config: Any) -> ft.FilamentTuple:
    return ft.FilamentTuple(getattr(config, "ask_manufacturer", None), getattr(config, "ask_type", None),
                            getattr(config, "ask_subtype", None), getattr(config, "ask_color", None))


def entry_ask(entry: dict[str, Any]) -> ft.FilamentTuple:
    return ft.FilamentTuple(entry.get("filament_manufacturer"), entry.get("filament_type"), entry.get("filament_subtype"),
                            entry.get("filament_color"))


def _label(i: int) -> str:
    return f"T{i}"


def _slot_text(slot: dict) -> str:
    t = ft.slot_tuple(slot)
    return " ".join(p for p in (t.manufacturer, t.type, t.subtype, filament_color.describe(t.color)) if p) \
        or "unknown filament"


def _first_match(ask: ft.FilamentTuple, loaded: list, conflicts: AbstractSet[int]) -> int | None:
    for i, slot in enumerate(loaded):
        if is_loaded(slot) and i not in conflicts and ft.satisfies(ask, ft.slot_tuple(slot)):
            return i
    return None


def _why_not(ask: ft.FilamentTuple, loaded: list, conflicts: AbstractSet[int], prefix: str = "") -> list[str]:
    """One line per slot saying why it does not satisfy `ask`."""
    wanted = ft.describe(ask)
    out = []
    for i, slot in enumerate(loaded):
        if not is_loaded(slot):
            out.append(f"{prefix}{_label(i)} is empty")
        elif i in conflicts:
            out.append(f"{prefix}{_label(i)}: bound spool conflicts with what the printer reports")
        else:
            out.append(f"{prefix}{_label(i)}: {_slot_text(slot)}; wanted {wanted}")
    return out


def _pinned(i: int, loaded: list, conflicts: AbstractSet[int], prefix: str = "") -> str | None:
    """Why pinned slot `i` cannot be used (None = it can)."""
    if not (0 <= i < len(loaded)):
        return f"{prefix}{_label(i)} does not exist on this printer"
    if not is_loaded(loaded[i]):
        return f"{prefix}{_label(i)} is empty"
    if i in conflicts:
        return f"{prefix}{_label(i)}: bound spool conflicts with what the printer reports"
    return None


def evaluate(config: Any, loaded: list[dict[str, Any]] | None, conflicts: AbstractSet[int] = frozenset()) -> Verdict:
    """Can the printer holding `loaded` print `config`'s filament? `conflicts` = slot indexes in conflict with their bound spool
    (see `conflicts_for`); such a slot satisfies no ask and a pinned conflicting slot makes the printer ineligible."""
    loaded = list(loaded or [])
    fmap = getattr(config, "filament_map", None) or []
    tool_index = getattr(config, "tool_index", None)

    if fmap:
        plan: list[SlotUse] = []
        reasons: list[str] = []
        unmatched: list[int] = []
        for n, entry in enumerate(fmap, start=1):
            mf = entry.get("model_filament")
            prefix = f"colour {mf if mf is not None else n}: "
            pin = entry.get("tool_index")
            if pin is not None:
                problem = _pinned(int(pin), loaded, conflicts, prefix)
                if problem:
                    reasons.append(problem)
                    unmatched.append(mf if mf is not None else n)
                else:
                    plan.append(SlotUse(mf, int(pin)))
                continue
            ask = entry_ask(entry)
            idx = _first_match(ask, loaded, conflicts)
            if idx is not None:
                plan.append(SlotUse(mf, idx))
            elif not loaded and not ask.is_undefined():
                reasons.append(f"{prefix}no filament configured")
                unmatched.append(mf if mf is not None else n)
            else:
                reasons.append(f"{prefix}no loaded filament matches {ft.describe(ask)}" if not loaded else "")
                reasons.extend(_why_not(ask, loaded, conflicts, prefix))
                unmatched.append(mf if mf is not None else n)
        reasons = [r for r in reasons if r]
        return Verdict(not reasons, plan if not reasons else [], reasons, unmatched)

    if tool_index is not None:
        problem = _pinned(int(tool_index), loaded, conflicts)
        return Verdict(False, [], [problem], [1]) if problem else Verdict(True, [SlotUse(None, int(tool_index))])

    ask = config_ask(config)
    idx = _first_match(ask, loaded, conflicts)
    if idx is not None:
        return Verdict(True, [SlotUse(None, idx)])
    if ask.is_undefined() and not loaded:
        return Verdict(True)                                    # a printer with no slots on record prints a "defer" ask on whatever it has
    if not loaded:
        return Verdict(False, [], ["no filament configured"], [1])
    return Verdict(False, [], _why_not(ask, loaded, conflicts), [1])


def is_multicolour(config: Any) -> bool:
    """A config that prints two or more colours (its filament_map routes 2+ model filaments)."""
    return len(getattr(config, "filament_map", None) or []) >= 2


def evaluate_for_printer(config: Any, printer: Any, conflicts: AbstractSet[int] = frozenset()) -> Verdict:
    """`evaluate` against `printer`'s loaded slots, plus the printer's own policy: a "single colour only" printer never takes
    multicolour work (BIZ-358). `printer` None = no slots on record."""
    topology = getattr(printer, 'topology', None) if printer is not None else None
    if printer is not None and topology is None:
        return Verdict(False, [], ['Printer topology is not configured; refresh it'])
    if isinstance(topology, dict):
        if getattr(printer, 'topology_error', None):
            return Verdict(False, [], ['Printer topology is stale; refresh it'])
        if not any(position.get("filament") is not None for position in topology["positions"]):
            return Verdict(False, [], ['No filament loaded'])
        if is_multicolour(config) and not topology['swapping']:
            return Verdict(False, [], ['Printer does not support filament swapping'])
    if printer is not None and printer.single_colour_only and is_multicolour(config):
        return Verdict(False, [], [f"{printer.name} takes single-colour work only"])
    return evaluate(config, (printer.loaded_filaments if printer is not None else None) or [], conflicts)


def slot_for_config(config: Any, loaded: list[dict[str, Any]] | None, conflicts: AbstractSet[int] = frozenset(), plan: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """The slot the config prints with (its first colour's), or None. With a stored `plan` (claim time) that wins."""
    loaded = list(loaded or [])
    if plan is None:
        verdict = evaluate(config, loaded, conflicts)
        use = verdict.plan[0] if verdict.eligible and verdict.plan else None
    else:
        use = SlotUse(plan[0].get("model_filament"), plan[0]["slot"]) if plan else None
    return loaded[use.slot] if use is not None and 0 <= use.slot < len(loaded) else None


def plan_from_json(raw: object) -> list[SlotUse] | None:
    """A stored `slot_plan` (list of {model_filament, slot}), or None when absent / malformed."""
    if not isinstance(raw, list):
        return None
    out = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("slot"), int):
            return None
        ident = item.get("identity")
        out.append(SlotUse(item.get("model_filament"), item["slot"], ident if isinstance(ident, dict) else None))
    return out


_IDENTITY_KEYS = ("position_id", "type", "subtype", "manufacturer", "color")


def slot_identity(slot: dict | None) -> dict:
    return {k: (slot or {}).get(k) for k in _IDENTITY_KEYS}


def pin_identities(plan: list[SlotUse], loaded: list[dict[str, Any]] | None) -> list[SlotUse]:
    """`plan` with each slot's current identity recorded (claim time), so dispatch can tell the slot still holds that filament."""
    loaded = list(loaded or [])
    return [SlotUse(u.model_filament, u.slot, slot_identity(loaded[u.slot]) if 0 <= u.slot < len(loaded) else None)
            for u in plan]


def plan_for(config: Any, loaded: list[dict[str, Any]] | None) -> list[SlotUse]:
    """The slots `config` prints from: the plan stored when a printer claimed the job, else a fresh match (nothing stored yet, or an
    estimate / debug / manual-completion path that never claims). Empty when the printer cannot satisfy the ask."""
    if config is None:
        return []
    stored = plan_from_json(getattr(config, "slot_plan", None))
    if stored is not None:
        return stored
    return evaluate(config, loaded).plan


def plan_to_json(plan: list[SlotUse]) -> list[dict[str, Any]]:
    return [u.as_dict() for u in plan]


def resolved_filament_map(config: Any, plan: list[SlotUse]) -> list[dict[str, Any]] | None:
    """The slicer's `[{model_filament, tool_index}]` for a multi-colour config (None for a single-filament one). Only the routing is
    kept: the asks that produced it must not change the slice-cache key."""
    if not getattr(config, "filament_map", None):
        return None
    return [{"model_filament": u.model_filament, "tool_index": u.slot} for u in plan]


def still_loaded(plan: list[SlotUse], loaded: list[dict[str, Any]] | None) -> str | None:
    """Why a plan made at claim time no longer holds (a planned slot's filament was removed), else None."""
    loaded = list(loaded or [])
    for u in plan:
        if not (0 <= u.slot < len(loaded)) or not is_loaded(loaded[u.slot]):
            return f"the filament in {_label(u.slot)} was removed"
        if u.identity is not None and slot_identity(loaded[u.slot]) != u.identity:
            return f"the filament in {_label(u.slot)} changed since the job was claimed"
    return None


def spool_tuple(spool: InvSpool) -> ft.FilamentTuple:
    m = getattr(spool, "material", None)
    if m is None:
        return ft.FilamentTuple()
    return ft.FilamentTuple(m.vendor, m.material, m.subtype, m.color_hex)


def conflicting_slots(loaded: list[dict[str, Any]] | None, spools_by_ref: dict) -> set[int]:
    """Indexes of slots whose bound spool's material differs from the slot's own tuple in any part known on both sides.
    Only a slot the hardware reports (`reported`, set by the hardware-report merge) can conflict; a hand-entered one never does, because
    the operator set tuple and binding together."""
    out: set[int] = set()
    for i, slot in enumerate(loaded or []):
        if not slot.get("reported"):
            continue
        ref = inventory_refs.slot_spool_ref(slot)
        spool = spools_by_ref.get(ref) if ref is not None else None
        reported = ft.slot_tuple(slot)
        if spool is None:
            continue
        bound, named = spool_tuple(spool), slot.get("named_subtypes")
        if isinstance(named, list) and bound.subtype not in named:    # the printer can't tell PLA+ from PLA, but it would say PLA-CF
            reported = replace(reported, subtype=None)
        if ft.conflicts(reported, bound):
            out.add(i)
    return out


async def conflicts_for(loaded: list[dict[str, Any]] | None) -> set[int]:
    """`conflicting_slots` against the active inventory provider's current spools (empty without bound slots, a provider, or data:
    an unreachable inventory must never stop matching)."""
    # only a hardware-reported slot can conflict, so no provider call unless one of those is bound
    if not any(s.get("reported") and inventory_refs.slot_spool_ref(s) is not None for s in loaded or []):
        return set()
    try:
        spools = await inventory_read.spools()
    except Exception:
        logger.warning("Inventory unreadable while checking slot conflicts")
        return set()
    return conflicting_slots(loaded, {s.ref: s for s in spools or []})
