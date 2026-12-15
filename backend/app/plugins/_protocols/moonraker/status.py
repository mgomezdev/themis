"""Typed view of a Moonraker `printer.objects` status payload (`notify_status_update` params / `printer.objects.query` result).

Only the fields `MoonrakerClientBase._apply_status` reads are modelled; everything else (`configfile`, vendor objects) is left in the
cleaned dict. See `plugins/_protocols/payload.py` for the drop-and-warn policy."""
from __future__ import annotations

from typing import Any

from ..payload import Number, PayloadModel, PyFloat, PyInt, Scalar


class Webhooks(PayloadModel):
    state: str | None = None
    state_message: str | None = None


class PrintInfo(PayloadModel):
    current_layer: PyInt | None = None      # `MoonrakerState.layer_num` is an int
    total_layer: PyInt | None = None


class PrintStats(PayloadModel):
    message: str | None = None
    state: str = "standby"
    filename: str | None = None
    print_duration: Number | None = None
    total_duration: Number | None = None
    filament_used: Number | None = None      # mm of filament extruded by the current/last print
    info: PrintInfo | None = None


class DisplayStatus(PayloadModel):
    progress: Number | None = None


class Heater(PayloadModel):
    """`heater_bed` and every `extruder*` object."""
    temperature: Number = 0.0
    target: Number = 0.0


class Toolhead(PayloadModel):
    extruder: str | None = None
    homed_axes: str | None = None


class Fan(PayloadModel):
    speed: PyFloat | None = None


class GcodeMove(PayloadModel):
    speed_factor: PyFloat | None = None


class MoonrakerStatus(PayloadModel):
    webhooks: Webhooks | None = None
    print_stats: PrintStats | None = None
    display_status: DisplayStatus | None = None
    heater_bed: Heater | None = None
    toolhead: Toolhead | None = None
    fan: Fan | None = None
    gcode_move: GcodeMove | None = None
    # `extruder`, `extruder1`… are decoded one by one (their count is per printer) with `Heater`.


class RpcResult(PayloadModel):
    """The `result` object of a JSON-RPC reply, for the keys the client acts on."""
    state: Scalar = None
    state_message: str | None = None
    klippy_state: Scalar = None
    hostname: str | None = None              # `printer.info`
    software_version: str | None = None      # `printer.info`: the Klipper version
    system_info: dict[str, Any] | None = None    # `machine.system_info`
    objects: list[Any] | None = None         # `printer.objects.list`
    status: dict[str, Any] | None = None
    webcams: list[Any] | None = None
