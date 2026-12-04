"""Laminus' offline `FormatProvider`: Orca vocabulary (curated keys + labels, `; filament used` lines) over local files.
Never touches the network; constructed with no arguments."""
from __future__ import annotations

from ..contract import CuratedSetting, OverrideInspection, PlateEstimate, PlateObjects, SettingTranslation
from ..format_provider import FormatProvider
from . import gcode, objects, overrides
from .translation import TranslationRule, parse_rules


def _translation_rules() -> tuple[TranslationRule, ...]:
    """The Laminus plugin's setting translations as the host resolves them (saved > defaults.toml), read at call time so the
    New Job check shows what slicing will do. A broken saved list translates nothing rather than failing the check."""
    from ....plugins.host import plugin_host
    try:
        return parse_rules(plugin_host.effective_settings("laminus").get("translation_rules"))
    except Exception:
        return ()


class LaminusFormatProvider(FormatProvider):
    def curated_settings(self) -> tuple[CuratedSetting, ...]:
        return overrides.CURATED_SETTINGS

    def parse_estimates(self, artifact_path: str, plate_number: int | None = None) -> PlateEstimate:
        grams, seconds, per_extruder = gcode.parse_gcode_estimates(artifact_path, plate_number)
        return PlateEstimate(grams=grams, seconds=seconds,
                             per_extruder_grams=tuple(per_extruder) if per_extruder is not None else None)

    def inspect_overrides(self, source_project: str, merged_config: dict, slots: int) -> OverrideInspection:
        return overrides.inspect_overrides(source_project, merged_config, slots, _translation_rules())

    def embedded_overrides(self, source_project: str) -> dict:
        return overrides.embedded_process_overrides(source_project, _translation_rules())

    def setting_translations(self, source_project: str) -> tuple[SettingTranslation, ...]:
        _, notes = overrides.embedded_process_overrides_with_notes(source_project, _translation_rules())
        return tuple(SettingTranslation(n.key, n.action, n.from_value, n.to_key, n.to_value) for n in notes)

    def parse_plate_objects(self, artifact_path: str, plate_number: int | None = None) -> PlateObjects | None:
        return objects.parse_plate_objects(artifact_path, plate_number)
