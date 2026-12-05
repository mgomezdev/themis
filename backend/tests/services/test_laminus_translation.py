"""Setting translation for settings carried from an uploaded 3MF (BIZ-385): each rule type, precedence (translation happens on
the 3MF's own changes, before the job > 3MF > printer merge), the shipped defaults, the New Job check and the slice-cache salt."""
from __future__ import annotations

import io
import json
import zipfile

import pytest
from pydantic import ValidationError

from app.plugins.defaults import defaults_of
from app.services import slice_cache
from app.services.providers import contract as c
from app.services.providers.laminus import overrides
from app.services.providers.laminus.connection import PLUGIN_VERSION, LaminusConnection, LaminusSettings
from app.services.providers.laminus.producer import LaminusGcodeProducer
from app.services.providers.laminus.translation import Translation, TranslationRule, parse_rules, translate
from tests.services.test_laminus_producer import MAPPED, _sent_extra_config, primed  # noqa: F401  (fixture)
from tests.services.test_slicing_provider_contract import URL, sidecar  # noqa: F401  (fixture)


def R(**kw) -> TranslationRule:
    return TranslationRule(**kw)


# ---- the rules ---------------------------------------------------------------------------------------------------------

def test_rename_moves_the_value_to_the_orca_key():
    out, notes = translate({"bambu_key": "3", "wall_loops": "2"}, [R(key="bambu_key", action="rename", to_key="orca_key")])
    assert out == {"orca_key": "3", "wall_loops": "2"}
    assert notes == (Translation("bambu_key", "rename", "3", "orca_key", "3"),)


def test_a_rename_onto_a_key_the_file_also_set_keeps_the_files_own_value():
    out, notes = translate({"bambu_key": "3", "orca_key": "5"}, [R(key="bambu_key", action="rename", to_key="orca_key")])
    assert out == {"orca_key": "5"}
    assert notes == (Translation("bambu_key", "drop", "3", None, None),)


def test_map_replaces_a_listed_value_and_passes_others_through():
    rule = R(key="ensure_vertical_shell_thickness", action="map", values={"enabled": "ensure_all"})
    assert translate({"ensure_vertical_shell_thickness": "enabled"}, [rule]) == (
        {"ensure_vertical_shell_thickness": "ensure_all"},
        (Translation("ensure_vertical_shell_thickness", "map", "enabled", "ensure_vertical_shell_thickness", "ensure_all"),))
    assert translate({"ensure_vertical_shell_thickness": "ensure_moderate"}, [rule]) == (
        {"ensure_vertical_shell_thickness": "ensure_moderate"}, ())             # untouched value: nothing reported


@pytest.mark.parametrize("value, expected", [
    ("-1", "0"), ("0", "0"), ("2", "2"), ("9", "5"), ("-0.5", "0"), ("7.5", "5"), ("120%", "5%"), (["-1"], ["0"]), ("auto", "auto"),
])
def test_clamp_bounds_numbers_keeps_their_form_and_ignores_non_numbers(value, expected):
    out, notes = translate({"k": value}, [R(key="k", action="clamp", min=0, max=5)])
    assert out == {"k": expected}
    assert bool(notes) == (value != expected)


def test_drop_never_reaches_the_slicer_and_is_reported():
    out, notes = translate({"gone": "1", "kept": "2"}, [R(key="gone", action="drop")])
    assert out == {"kept": "2"} and notes == (Translation("gone", "drop", "1", None, None),)


def test_the_first_rule_for_a_key_wins_and_unmentioned_keys_pass_through():
    rules = [R(key="k", action="clamp", min=0), R(key="k", action="drop")]
    assert translate({"k": "-1", "other": "x"}, rules)[0] == {"k": "0", "other": "x"}


@pytest.mark.parametrize("bad", [
    {"key": "k", "action": "rename"}, {"key": "k", "action": "map"}, {"key": "k", "action": "map", "values": {}},
    {"key": "k", "action": "clamp"}, {"key": "k", "action": "clamp", "min": 5, "max": 1}, {"key": "", "action": "drop"},
    {"key": "k", "action": "explode"}, {"key": "  ", "action": "drop"}, {"key": "k", "action": "rename", "to_key": " k "},
    {"key": "k", "action": "map", "values": {"a": " "}},
])
def test_an_incomplete_rule_is_rejected(bad):
    with pytest.raises(ValidationError):
        TranslationRule.model_validate(bad)


def test_the_shipped_defaults_express_the_biz_352_clamps():
    rules = parse_rules(defaults_of("laminus").settings["translation_rules"])
    out, _ = translate({"raft_first_layer_expansion": "-1", "tree_support_wall_count": "-1"}, rules)
    assert out == {"raft_first_layer_expansion": "0", "tree_support_wall_count": "0"}


# ---- carried 3MF settings ------------------------------------------------------------------------------------------------

def _orca_3mf(tmp_path, settings: dict, process_diff: list[str]):
    path = tmp_path / "m.3mf"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Metadata/project_settings.config",
                    json.dumps({**settings, "different_settings_to_system": [";".join(process_diff), "", ""]}))
    path.write_bytes(buf.getvalue())
    return path


RULES = (R(key="raft_first_layer_expansion", action="clamp", min=0), R(key="bambu_only", action="drop"))


def test_carried_settings_are_translated_and_untouched_without_rules(tmp_path):
    path = _orca_3mf(tmp_path, {"raft_first_layer_expansion": "-1", "bambu_only": "x", "wall_loops": "4"},
                     ["raft_first_layer_expansion", "bambu_only", "wall_loops"])
    assert overrides.embedded_process_overrides(path, RULES) == {"raft_first_layer_expansion": "0", "wall_loops": "4"}
    assert overrides.embedded_process_overrides(path) == {"raft_first_layer_expansion": "-1", "bambu_only": "x", "wall_loops": "4"}


def test_the_new_job_check_reports_what_was_translated_or_dropped(tmp_path):
    path = _orca_3mf(tmp_path, {"raft_first_layer_expansion": "-1", "bambu_only": "x", "wall_loops": "4"},
                     ["raft_first_layer_expansion", "bambu_only", "wall_loops"])
    found = overrides.inspect_overrides(path, {"wall_loops": "4"}, 1, RULES)
    assert found.translations == (
        c.SettingTranslation("raft_first_layer_expansion", "clamp", "-1", "raft_first_layer_expansion", "0"),
        c.SettingTranslation("bambu_only", "drop", "x", None, None))
    assert not found.has_findings                    # translations are shown, but alone they need no decision


def test_a_setting_renamed_into_a_curated_key_is_compared_as_that_key(tmp_path):
    path = _orca_3mf(tmp_path, {"bambu_rafts": "2"}, ["bambu_rafts"])
    found = overrides.inspect_overrides(path, {"raft_layers": "0"}, 1, (R(key="bambu_rafts", action="rename", to_key="raft_layers"),))
    assert found.setting_changes == (c.SettingChange("raft_layers", "2", "0"),)


def test_a_curated_setting_with_a_rule_is_compared_by_its_translated_value_and_reported_once(tmp_path):
    path = _orca_3mf(tmp_path, {"raft_layers": "-2"}, ["raft_layers"])
    clamp = (R(key="raft_layers", action="clamp", min=0),)
    found = overrides.inspect_overrides(path, {"raft_layers": "0"}, 1, clamp)
    assert [t.key for t in found.translations] == ["raft_layers"]
    assert found.setting_changes == ()                  # the translated value equals the printer's: no change
    dropped = overrides.inspect_overrides(path, {"raft_layers": "0"}, 1, (R(key="raft_layers", action="drop"),))
    assert dropped.setting_changes == () and [t.key for t in dropped.translations] == ["raft_layers"]


def test_the_producer_sends_the_translated_3mf_settings_and_the_job_still_wins(sidecar, primed, tmp_path):  # noqa: F811
    path = _orca_3mf(tmp_path, {"raft_first_layer_expansion": "-1", "bambu_only": "x", "wall_loops": "4"},
                     ["raft_first_layer_expansion", "bambu_only", "wall_loops"])
    out = tmp_path / "out"
    out.mkdir()
    prod = LaminusGcodeProducer(LaminusConnection(LaminusSettings(url=URL)).slicing_provider(), version=PLUGIN_VERSION,
                                translation_rules=RULES)
    settings = c.SliceSettings(process_profile="0.20mm Standard", filaments=(c.FilamentChoice(1, "PLA", "PLA @A"),),
                               overrides={"wall_loops": "6"})
    prod.produce(c.ProduceRequest(path, c.InputKind.MODEL_3MF, 1, MAPPED, settings), out)
    assert _sent_extra_config(sidecar) == {"raft_first_layer_expansion": "0", "wall_loops": "6"}


def test_the_connection_hands_its_saved_rules_to_the_producer():
    conn = LaminusConnection(LaminusSettings(url=URL, translation_rules=[{"key": "k", "action": "drop"}]))
    assert conn.gcode_producer()._translation_rules == (R(key="k", action="drop"),)


# ---- slice cache --------------------------------------------------------------------------------------------------------

def test_the_shipped_defaults_are_the_cache_baseline():
    """Editing defaults.toml's rules changes slice output: it must also change cache keys. It does (the salt is empty only for
    the frozen baseline); this pins the baseline so such an edit is deliberate — update BASELINE_RULES_DIGEST knowingly."""
    from app.services.providers.laminus.connection import BASELINE_RULES_DIGEST, rules_digest
    assert rules_digest(parse_rules(defaults_of("laminus").settings["translation_rules"])) == BASELINE_RULES_DIGEST
    changed = [*defaults_of("laminus").settings["translation_rules"], {"key": "new_default", "action": "drop"}]
    assert LaminusConnection(LaminusSettings(url=URL, translation_rules=changed)).cache_salt() != ""


def test_the_cache_salt_is_empty_under_the_shipped_rules_and_tracks_customized_ones():
    shipped = defaults_of("laminus").settings["translation_rules"]
    renoted = [{**r, "note": "edited note"} for r in shipped]
    assert LaminusConnection(LaminusSettings(url=URL, translation_rules=renoted)).cache_salt() == ""   # a note isn't output
    assert LaminusConnection(LaminusSettings(url=URL, translation_rules=shipped)).cache_salt() == ""
    a = LaminusConnection(LaminusSettings(url=URL, translation_rules=[{"key": "k", "action": "drop"}])).cache_salt()
    b = LaminusConnection(LaminusSettings(url=URL, translation_rules=[{"key": "j", "action": "drop"}])).cache_salt()
    noted = LaminusConnection(LaminusSettings(url=URL, translation_rules=[{"key": "k", "action": "drop", "note": "why"}])).cache_salt()
    assert a and b and a != b and a == noted                                    # a note doesn't change output


def test_the_cache_key_includes_the_providers_salt_only_when_set(monkeypatch):
    from app.services.slicer_service import SliceRequest
    req = SliceRequest(job_id=1, source_3mf="", plate_number=1, machine_preset="M", process_preset="P",
                       filament_presets=["F"], provider_id="laminus")
    monkeypatch.setattr(slice_cache, "provider_cache_salt", lambda pid: "")
    plain = slice_cache.key_inputs(req, "hash", None, None)
    assert "provider_salt" not in plain.as_dict()
    monkeypatch.setattr(slice_cache, "provider_cache_salt", lambda pid: "rules:abc")
    salted = slice_cache.key_inputs(req, "hash", None, None)
    assert slice_cache.cache_key(salted) != slice_cache.cache_key(plain)
