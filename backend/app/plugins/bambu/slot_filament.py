"""Setting an AMS slot's filament: the material codes and the `ams_filament_setting` message (BIZ-453).

The printer stores a material code (`tray_info_idx`), a type, one colour and a nozzle range per slot. Only the generic codes are used:
a brand's own code would claim a product Themis can't verify. The message matches what Bambu Studio sends; it is not a documented API.
Checked on a P1S with firmware 01.07.00.00. Firmware with authorization control (P1: 01.08.02.00 and later) refuses it unless the
printer is in LAN-only Developer Mode."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ...services import filament_color
from ...services.abstract_printer_client import SlotFilament, SlotFilamentError
from ...services.filament_tuple import STANDARD, norm_name, split_type, subtype_key
from . import rfid

EXTERNAL = 254                                  # the external spool holder's tray id
_EXTERNAL_AMS = 255


@dataclass(frozen=True)
class Generic:
    tray_type: str
    code: str
    temp_min: int
    temp_max: int


# (type, subtype) -> the printer's generic material.
GENERICS: dict[tuple[str, str], Generic] = {
    ("pla", STANDARD): Generic("PLA", "GFL99", 190, 240),
    ("pla", "silk"): Generic("PLA", "GFL96", 190, 240),
    ("pla", "cf"): Generic("PLA-CF", "GFL98", 190, 240),
    ("petg", STANDARD): Generic("PETG", "GFG99", 220, 270),
    ("petg", "hf"): Generic("PETG", "GFG96", 220, 270),
    ("petg", "cf"): Generic("PETG-CF", "GFG98", 240, 270),
    ("pctg", STANDARD): Generic("PCTG", "GFG97", 240, 270),
    ("abs", STANDARD): Generic("ABS", "GFB99", 240, 280),
    ("asa", STANDARD): Generic("ASA", "GFB98", 240, 280),
    ("tpu", STANDARD): Generic("TPU", "GFU99", 200, 250),
    ("pa", STANDARD): Generic("PA", "GFN99", 240, 280),
    ("pa", "cf"): Generic("PA-CF", "GFN98", 260, 300),
    ("pc", STANDARD): Generic("PC", "GFC99", 260, 290),
    ("pva", STANDARD): Generic("PVA", "GFS99", 190, 240),
    ("hips", STANDARD): Generic("HIPS", "GFS98", 220, 270),
    ("pp", STANDARD): Generic("PP", "GFP97", 220, 250),
}
_FIBRES = ("cf", "gf")                          # a filled filament must never be set as the plain one: it prints hotter and wears the nozzle
# Codes that name a variant the tray's type does not ("PLA" + GFL96 = PLA Silk).
_CODE_SUBTYPES = {g.code: subtype for (_, subtype), g in GENERICS.items() if subtype != STANDARD}


def reported_subtype(tray: dict) -> tuple[str | None, bool]:
    """The tray's subtype, and whether the printer really said so. An untagged "PLA" slot can hold PLA+, matte, anything: the AMS has
    no field for the variant, so its "standard" is only a default."""
    base, subtype = split_type(tray.get("tray_type"))
    sb_base, sb_subtype = split_type(tray.get("tray_sub_brands"))          # "PLA Silk" names the variant the type alone may not
    if sb_base and norm_name(sb_base) == norm_name(base):
        return sb_subtype, True
    if subtype != STANDARD:
        return subtype, True
    named = _CODE_SUBTYPES.get(str(tray.get("tray_info_idx") or "").strip().upper())
    return (named, True) if named else (subtype, rfid.has_tag(tray))


def named_subtypes(base: str | None) -> list[str]:
    """The variants of this material a slot would have been reported as, so a plain report does rule them out. Not PLA+ or matte."""
    return sorted({*_FIBRES, *(subtype for (b, subtype) in GENERICS if b == norm_name(base) and subtype != STANDARD)})


def generic_for(filament: SlotFilament) -> Generic:
    base = norm_name(filament.type) or ""
    subtype = subtype_key(filament.subtype) or STANDARD
    found = GENERICS.get((base, subtype))
    if found is None and subtype not in _FIBRES:
        found = GENERICS.get((base, STANDARD))                             # "PLA matte" is PLA to the AMS
    if found is None:
        name = f"{filament.type}-{subtype.upper()}" if subtype in _FIBRES else filament.type
        raise SlotFilamentError(f"The AMS has no generic profile for {name}. Set this slot on the printer.")
    return found


def tray_color(color: str | None) -> str:
    """RRGGBBAA. The AMS shows one colour, so a multi-colour spool gets its first."""
    parsed = filament_color.parse(color)
    if parsed is None or not parsed.hexes:
        raise SlotFilamentError("This spool has no colour code, and the AMS needs one.")
    hex_ = parsed.hexes[0]
    return ("".join(c * 2 for c in hex_) if len(hex_) == 3 else hex_[:6]).upper() + "FF"


def check_slot(report: dict[str, Any], tray_id: int) -> dict[str, Any]:
    """The slot's tray as last reported. Raises when there is no such slot, no spool in it, or the spool's own tag decides."""
    if tray_id == EXTERNAL:
        tray = report.get("vt_tray")
        if not isinstance(tray, dict):
            raise SlotFilamentError("The printer does not report an external spool holder.")
        return tray
    ams = report.get("ams") or {}
    unit_id, slot = divmod(tray_id, 4)
    unit = next((u for u in ams.get("ams") or [] if str(u.get("id")) == str(unit_id)), None)
    if unit is None:
        raise SlotFilamentError("The printer does not report this AMS slot.")
    tray = next((t for t in unit.get("tray") or [] if str(t.get("id")) == str(slot)), {})
    if not _has_spool(ams, tray_id, tray):
        raise SlotFilamentError("There is no spool in this AMS slot. Load it first, then try again.")
    if rfid.has_tag(tray):
        raise SlotFilamentError("The AMS reads this spool's tag, so its filament can't be changed.")
    return tray


def _has_spool(ams: dict, tray_id: int, tray: dict) -> bool:
    """`tray_exist_bits` (hex, one bit per tray of the first four units) also covers a new spool that nobody has described yet."""
    if (tray.get("tray_type") or "").strip():
        return True
    try:
        return tray_id >= 16 or bool(int(str(ams["tray_exist_bits"]), 16) >> tray_id & 1)
    except (KeyError, ValueError):
        return True                             # the printer doesn't say: let it answer


def message(tray_id: int, filament: SlotFilament, sequence_id: str) -> dict[str, Any]:
    generic = generic_for(filament)
    low, high = generic.temp_min, generic.temp_max
    if filament.nozzle_temp_c:                  # the range must contain the temperature the spool asks for
        low, high = min(low, filament.nozzle_temp_c), max(high, filament.nozzle_temp_c)
    unit, slot = (_EXTERNAL_AMS, 0) if tray_id == EXTERNAL else divmod(tray_id, 4)
    return {
        "sequence_id": sequence_id, "command": "ams_filament_setting",
        "ams_id": unit, "slot_id": slot, "tray_id": EXTERNAL if tray_id == EXTERNAL else slot,
        "tray_info_idx": generic.code, "tray_type": generic.tray_type, "tray_color": tray_color(filament.color),
        "nozzle_temp_min": low, "nozzle_temp_max": high,
    }
