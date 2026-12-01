"""Typed view of a Bambu MQTT `device/<serial>/report` message (the `print` object), for the fields `BambuMQTTClient` acts on.

Coercions mirror what the client always did (`float()` / `int()` on the wire value), so every value that was accepted before still
is; a field that fails is dropped and logged by `plugins/_protocols/payload.py`, the rest of the message applies."""
from __future__ import annotations

from typing import Any

from .._protocols.payload import PayloadModel, PyFloat, PyInt, Scalar


class Tray(PayloadModel):
    """One AMS slot (or the external `vt_tray` spool holder)."""
    id: PyInt = 0
    tray_type: str | None = None
    tray_color: str | None = None
    tray_sub_brands: str | None = None
    tray_info_idx: Scalar = None
    tray_uuid: Scalar = None
    tag_uid: Scalar = None


class AmsUnit(PayloadModel):
    id: PyInt = 0
    tray: list[Tray] | None = None


class Ams(PayloadModel):
    ams: list[AmsUnit] | None = None
    tray_now: Scalar = None


class BambuPrint(PayloadModel):
    gcode_state: Scalar = None
    hms: list[Any] | None = None
    stg_cur: Scalar = None
    subtask_name: str | None = None
    mc_percent: PyFloat = 0.0
    mc_remaining_time: PyInt = 0
    layer_num: PyInt = 0
    total_layer_num: PyInt = 0
    nozzle_temper: PyFloat = 0.0
    bed_temper: PyFloat = 0.0
    chamber_temper: PyFloat = 0.0
    cooling_fan_speed: PyInt = 0         # 0-15 gears
    big_fan1_speed: PyInt = 0
    big_fan2_speed: PyInt = 0
    nozzle_diameter: Scalar = None
    vt_tray: Tray | None = None
    ams: Ams | None = None


class BambuReport(PayloadModel):
    print: BambuPrint | None = None
