"""Responses of the printer-model registry and the model -> slicer machine profile mappings
(printer_models.py, printer_model_slicer_profiles.py)."""
from __future__ import annotations

from .common import ApiModel, Number
from .literals import ModelDormantReason


class PrinterModelOut(ApiModel):
    id: str
    plugin_id: str
    manufacturer_id: str
    manufacturer_name: str
    model_id: str
    display_name: str
    bed_mm: list[Number]
    toolheads: int
    enabled: bool
    dormant: bool
    dormant_reason: ModelDormantReason | None
    printer_count: int
    default_slicer_plugin_id: str | None


class PrinterModelListItem(PrinterModelOut):
    """The list adds the number of slicer profile mappings; the PATCH response does not carry it."""
    slicer_profile_count: int


class SlicerMappingOut(ApiModel):
    id: int
    model_uuid: str
    provider_plugin_id: str
    nozzle_diameter_mm: Number
    flow: str                           # written from a slicing provider's variant, which is not validated
    machine_profile: str
    is_default: bool


class MachineCandidateOut(ApiModel):
    name: str
    nozzle_diameter_mm: Number | None
    flow: str
    ref: str
    confidence: Number
    match_reason: str


class NozzleVariantOut(ApiModel):
    name: str
    nozzle_diameter_mm: Number | None
    flow: str
    ref: str
    is_default_guess: bool


class SlicerSuggestionsOut(ApiModel):
    provider_plugin_id: str | None
    available: bool
    candidates: list[MachineCandidateOut]
    variants: list[NozzleVariantOut]
    error: str | None
