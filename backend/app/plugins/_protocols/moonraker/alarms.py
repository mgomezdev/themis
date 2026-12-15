"""Klipper/Moonraker: `webhooks.state` ("startup"/"ready"/"shutdown"/"error") + `state_message`, and
`print_stats.state == "error"` + `print_stats.message` -> normalised alarms; filament sensors -> a runout warning (BIZ-439).
Shared by every Moonraker-protocol plugin."""
from __future__ import annotations

from ....services.abstract_printer_client import Alarm

STATUS_REFERENCE = "https://www.klipper3d.org/Status_Reference.html"
WEBHOOKS_HELP = f"{STATUS_REFERENCE}#webhooks"
PRINT_STATS_HELP = f"{STATUS_REFERENCE}#print_stats"
SENSOR_HELP = f"{STATUS_REFERENCE}#filament_switch_sensor"
_SEVERITY = {"shutdown": "fatal", "error": "error", "startup": "warning"}


def _one_line(text: str) -> str:
    return " — ".join(line.strip() for line in text.splitlines() if line.strip())[:300]


def klipper_alarms(webhooks: dict | None, print_stats: dict | None) -> list[Alarm]:
    out: list[Alarm] = []
    wh = webhooks or {}
    state = wh.get("state")
    if state in _SEVERITY:
        default = "Klipper is starting up" if state == "startup" else f"Klipper is in the {state} state"
        msg = (wh.get("state_message") or "").strip() or default
        out.append(Alarm(code=f"KLIPPER_{state.upper()}", severity=_SEVERITY[state], message=_one_line(msg), source="klipper",
                         help_url=WEBHOOKS_HELP))
    ps = print_stats or {}
    if ps.get("state") == "error":
        msg = (ps.get("message") or "").strip() or "The print stopped with an error"
        out.append(Alarm(code="KLIPPER_PRINT_ERROR", severity="error", message=msg[:300], source="klipper", help_url=PRINT_STATS_HELP))
    return out


def runout_alarms(sensors: dict, *, printing: bool) -> list[Alarm]:
    """A filament sensor that reports no filament while a print is running or paused (a runout pauses the print)."""
    if not printing:
        return []
    empty = sorted(name for name, detected in sensors.items() if detected is False)
    if not empty:
        return []
    return [Alarm(code="FILAMENT_RUNOUT", severity="warning", source="klipper", help_url=SENSOR_HELP,
                  message=f"Filament runout on sensor {', '.join(empty)}: the print pauses until filament is loaded")]
