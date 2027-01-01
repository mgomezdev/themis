"""The Spoolman plugin owns how Spoolman's single free-text `material` becomes the contract's type + subtype."""
import pytest

from app.plugins.spoolman.provider import to_material


def raw(material):
    return {"id": 3, "name": "x", "material": material, "color_hex": "ff0000", "vendor": {"name": "Acme"}, "extra": {}}


@pytest.mark.parametrize("text,expected", [
    ("PLA", ("PLA", "standard")), ("PLA+", ("PLA", "plus")), ("PLA-CF", ("PLA", "cf")), ("PETG GF", ("PETG", "gf")),
    ("PLA Silk", ("PLA", "silk")), (None, (None, None)), ("", (None, None)),
])
def test_spoolman_material_string_is_split_into_type_and_subtype(text, expected):
    m = to_material(raw(text))
    assert (m.material, m.subtype) == expected
    assert (m.vendor, m.color_hex) == ("Acme", "#FF0000")


@pytest.mark.parametrize("extra,expected", [
    ({"multi_color_hexes": "ff0000,0000ff", "multi_color_direction": "coaxial"}, "#FF0000,#0000FF"),
    ({"multi_color_hexes": "FF0000, ffff00 ,0000FF", "multi_color_direction": "longitudinal"}, "#FF0000>#FFFF00>#0000FF"),
    ({"multi_color_hexes": "ff0000,0000ff"}, "#FF0000,#0000FF"),                 # no direction: side by side
    ({"multi_color_hexes": "00ff00", "multi_color_direction": "coaxial"}, "#FF0000"),   # one hex is not a multi-colour
    ({"multi_color_hexes": "", "multi_color_direction": "longitudinal"}, "#FF0000"),
    ({}, "#FF0000"),
])
def test_spoolman_multi_color_becomes_one_color_text(extra, expected):
    """BIZ-311: coaxial multi-colours join with `,`, longitudinal (gradient) with `>`; otherwise `color_hex` as before."""
    assert to_material({**raw("PLA"), **extra}).color_hex == expected


@pytest.mark.parametrize(("extra", "expected"), [({"settings_extruder_temp": 215}, 215), ({"settings_extruder_temp": None}, None), ({}, None)])
def test_the_printing_temperature_is_the_one_spoolman_has(extra, expected):
    assert to_material({**raw("PLA"), **extra}).nozzle_temp_c == expected
