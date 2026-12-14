"""Typed view of an Elegoo Centauri SDCP status / attributes message, for the fields `ElegooCentauriClient` reads.

Coercions mirror what the client always did (`float()` / `int()` on the wire value), so a value that was accepted before still is;
a field that fails is dropped and logged by `plugins/_protocols/payload.py` and the state keeps its default for it, exactly as when
the printer omits it."""
from __future__ import annotations

from typing import Any

from .._protocols.payload import PayloadModel, PyFloat, PyInt, Scalar


class PrintInfoBlock(PayloadModel):
    Status: Scalar = None
    ErrorNumber: Scalar = None           # coerced leniently by the client (a non-number reads as 0)
    Filename: str | None = None
    TaskId: str | None = None
    TotalTicks: PyFloat = 0.0
    CurrentTicks: PyFloat = 0.0
    TotalLayer: PyInt = 0
    CurrentLayer: PyInt = 0
    Progress: PyFloat = 0.0
    PrintSpeedPct: PyInt = 100
    PrintSpeed: PyInt = 100              # fallback key on older firmware


class FanSpeedBlock(PayloadModel):
    ModelFan: PyInt = 0
    AuxiliaryFan: PyInt = 0
    BoxFan: PyInt = 0


class LightBlock(PayloadModel):
    SecondLight: Scalar = False
    RgbLight: list[Any] | None = None


class EnvelopeDataBlock(PayloadModel):
    MainboardID: str | None = None


class StatusBody(PayloadModel):
    CurrentStatus: list[Any] | Scalar = None
    PrintInfo: PrintInfoBlock | None = None
    CurrentFanSpeed: FanSpeedBlock | None = None
    LightStatus: LightBlock | None = None
    TempOfNozzle: PyFloat = 0.0
    TempTargetNozzle: PyFloat = 0.0
    TempOfHotbed: PyFloat = 0.0
    TempTargetHotbed: PyFloat = 0.0
    TempOfBox: PyFloat = 0.0
    TempTargetBox: PyFloat = 0.0


class StatusMessage(PayloadModel):
    Status: StatusBody | None = None
    Data: EnvelopeDataBlock | None = None


class Envelope(PayloadModel):
    """Just enough of any SDCP message to route it."""
    Topic: str | None = None


class AttributesBlock(PayloadModel):
    MainboardID: str | None = None
    FirmwareVersion: str | None = None
    MachineName: str | None = None


class AttrInnerBlock(PayloadModel):
    Data: AttributesBlock | None = None


class AttributesMessage(PayloadModel):
    Attributes: AttributesBlock | None = None
    Data: AttrInnerBlock | None = None
