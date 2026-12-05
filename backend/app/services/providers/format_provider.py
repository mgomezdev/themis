"""Offline file-format provider (BIZ-281, decision in docs/architecture/3mf-ownership.md).

Slicer vocabulary that is pure local work on files Themis already holds: which settings a job may override (and their
labels), comparing a project's embedded settings with a merged preset config, and reading print estimates out of sliced
gcode / archives. No network, no server URL, so it works with no slicing server configured; `get_format_provider()`
(in `providers/slicing.py`) never returns None. Network work (catalog, merged config, slice, arrange) stays on
`SlicingProvider`. Returns the neutral frozen DTOs from `providers/contract.py`; routes serialize them to the JSON the
frontend already reads.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from .contract import CuratedSetting, OverrideInspection, PlateEstimate, PlateObjects, SettingTranslation


class FormatProvider(ABC):
    @abstractmethod
    def curated_settings(self) -> tuple[CuratedSetting, ...]:
        """The high-impact setting keys (with display labels) that job-level overrides and the embedded-settings
        view may touch. Order is display order."""

    @abstractmethod
    def parse_estimates(self, artifact_path: str, plate_number: int | None = None) -> PlateEstimate:
        """Grams / seconds / per-extruder grams from a sliced artifact (gcode or sliced archive); each field None
        independently when it can't be read. `plate_number` picks the plate inside a multi-plate archive."""

    @abstractmethod
    def inspect_overrides(self, source_project: str, merged_config: dict[str, Any], slots: int) -> OverrideInspection:
        """Compare a project file's embedded settings with `merged_config` (what the chosen presets would produce)
        and the printer's `slots` capacity."""

    def embedded_overrides(self, source_project: str) -> dict[str, Any]:
        """The process settings a project file's author changed from the file's own system preset, as {key: value}
        (values exactly as the file stores them). Slicing re-applies them onto whichever preset the routed printer
        slices with. {} when the file records none (or the provider can't tell). Default: none."""
        return {}

    def setting_translations(self, source_project: str) -> tuple[SettingTranslation, ...]:
        """What the provider rewrites or drops among `embedded_overrides` before slicing (BIZ-385: e.g. a Bambu value
        Orca doesn't accept). Printer-independent. Default: nothing."""
        return ()

    def parse_plate_objects(self, artifact_path: str, plate_number: int | None = None) -> PlateObjects | None:
        """The labelled objects (and bed) of a sliced artifact, for the plate map (BIZ-404). None when the artifact
        carries no object labels or the provider can't read them. Default: none."""
        return None

    def curated_keys(self) -> tuple[str, ...]:
        return tuple(s.key for s in self.curated_settings())
