"""Filament colour kinds and keys (BIZ-311). `contracts/filament-color-cases.json` is also run by frontend/src/lib/filamentColor.test.ts,
so the two implementations can't drift."""
import json
from pathlib import Path

import pytest

from app.services import filament_color as fc
from app.services import filament_tuple as ft
from app.services.filament_matching import _slot_text

CORPUS = json.loads((Path(__file__).resolve().parents[3] / "contracts" / "filament-color-cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CORPUS["parse"], ids=lambda c: repr(c["text"]))
def test_parse_key_and_describe(case):
    parsed = fc.parse(case["text"])
    assert (parsed.kind if parsed else None) == case["kind"]
    assert fc.key(case["text"]) == case["key"]
    assert fc.describe(case["text"]) == case["describe"]


@pytest.mark.parametrize("case", CORPUS["match"], ids=lambda c: c["covers"])
def test_a_slot_colour_satisfies_an_ask_colour(case):
    """Through the one matching rule, so the tuple uses the colour key."""
    ask = ft.FilamentTuple.of(color=case["ask"])
    slot = ft.FilamentTuple.of(type="PLA", subtype="standard", color=case["slot"])
    assert ft.satisfies(ask, slot) is case["match"]


def test_a_slot_and_its_spool_conflict_on_a_different_colour_kind():
    slot = ft.FilamentTuple.of(color="#FF0000,#0000FF")
    assert not ft.conflicts(slot, ft.FilamentTuple.of(color="#0000ff,#ff0000"))
    assert ft.conflicts(slot, ft.FilamentTuple.of(color="#FF0000>#0000FF"))


def test_reasons_name_both_colours_as_written():
    """The operator sees the slot's and the ask's colour in their own kind, not a mangled hex."""
    assert ft.describe(ft.FilamentTuple.of(type="PLA", color="#ff0000,#0000ff")) == "PLA #FF0000,#0000FF"
    assert ft.describe(ft.FilamentTuple.of(color="Rainbow")) == "Rainbow"
    assert _slot_text({"type": "PLA", "subtype": "silk", "color": "#ff0000>#ffff00"}) == "PLA silk #FF0000>#FFFF00"
    assert _slot_text({"type": "PLA", "color": "ff0000"}) == "PLA standard #FF0000"


@pytest.mark.parametrize("color,label", [
    ("#FF0000", "pla-FF0000"),                             # single hex: unchanged
    ("#FF0000>#0000FF", "pla-FF0000-0000FF"),              # no `>` / `#` / `,` in a filename (Windows rejects `>`)
    ("#ff0000, #0000ff", "pla-ff0000-0000ff"),
    ("Silk  Gold", "pla-Silk-Gold"),
    ("##", "pla"),
])
def test_generated_file_labels_stay_portable(color, label):
    from app.api.routes.project_generate import _filament_label
    assert _filament_label(ft.FilamentTuple.of(type="PLA", subtype="any", color=color)) == label
