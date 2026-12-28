"""The U1's alarms: the shared Klipper/Moonraker ones (`plugins/_protocols/moonraker/alarms.py`, re-exported here), plus the
faults its firmware raises through `exception_manager` (`{"id", "index", "code", "level", "message"}`; Snapmaker's Moonraker
fork, `components/exception_manager.py`). Level 1 is information, 2 asks for a pause, 3 for a stop."""
from __future__ import annotations

from typing import Any

from ...services.abstract_printer_client import Alarm
from .._protocols.moonraker.alarms import klipper_alarms

__all__ = ["exception_alarms", "klipper_alarms"]

ERROR_CODES_HELP = "https://wiki.snapmaker.com/en/snapmaker_u1/troubleshooting/u1_error_codes"
_TOOLHEAD_MODULE = 523      # `index` is then the tool number


def exception_alarms(faults: list[dict[str, Any]]) -> list[Alarm]:
    """Faults at level 2 and up -> alarms, one per (id, index, code). Odd entries are skipped, never raised on."""
    out: dict[str, Alarm] = {}
    for fault in faults:
        try:
            module, index, code = int(fault["id"]), int(fault["index"]), int(fault["code"])
            level = int(fault.get("level", 3))
        except (KeyError, TypeError, ValueError):
            continue
        if level < 2:
            continue
        text = " ".join(str(fault.get("message") or "").split()) or f"Printer fault {module}-{index}-{code}"
        text = text[0].upper() + text[1:]
        if module == _TOOLHEAD_MODULE:
            text = f"T{index}: {text}"
        key = f"U1_{module}_{index}_{code}"
        out[key] = Alarm(code=key, severity="warning" if level == 2 else "error", message=text[:300], source="snapmaker",
                         help_url=ERROR_CODES_HELP)
    return list(out.values())
