"""Tests for remap_3mf() — standalone tool-routing for a prepared 3MF.

Paint node construction:
  - Filament 1 = state 3  (state = filament + 2).  Encoded via encode_nodes(("L", 3)) == "0C".
  - Mapping {1: 2} (filament 1 → tool_index 2): new_state = tool_index + 3 = 5.
  - Expected remapped node: ("L", 5).
"""
import re
import zipfile
from itertools import permutations

import pytest

from app.plugins._protocols.three_mf.paint_remap import encode_nodes, decode_nodes
from app.plugins._protocols.three_mf.remap import remap_3mf


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _prepared(tmp_path, *, paint=None, object_extruder="1", with_model_settings=True):
    p = tmp_path / "prepared.3mf"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
        if paint is not None:
            z.writestr(
                "3D/Objects/o.model",
                f'<model><triangle paint_color="{paint}"/></model>',
            )
        z.writestr("Metadata/project_settings.config", "{}")
        if with_model_settings:
            z.writestr(
                "Metadata/model_settings.config",
                f'<?xml version="1.0"?>\n<config><object id="1">'
                f'<metadata key="extruder" value="{object_extruder}"/></object></config>',
            )
    return p


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_remap_3mf_tool_index_sets_object_extruder(tmp_path):
    p = _prepared(tmp_path, object_extruder="1")
    remap_3mf(p, tool_index=2)  # tool 2 -> extruder 3
    with zipfile.ZipFile(p) as z:
        ms = z.read("Metadata/model_settings.config").decode("utf-8")
    assert 'key="extruder" value="3"' in ms


def test_remap_3mf_filament_map_remaps_paint_and_object(tmp_path):
    # filament 1 → state 3, encoded as "0C"
    painted = encode_nodes(("L", 3))
    p = _prepared(tmp_path, paint=painted, object_extruder="1")
    remap_3mf(p, filament_map=[{"model_filament": 1, "tool_index": 2}])  # filament1 -> tool2 (ext3)
    with zipfile.ZipFile(p) as z:
        obj = z.read("3D/Objects/o.model").decode("utf-8")
        ms = z.read("Metadata/model_settings.config").decode("utf-8")
    pc = re.search(r'paint_color="([^"]+)"', obj).group(1)
    # filament 1 (state 3) remapped to tool_index 2 → state 5
    assert decode_nodes(pc) == ("L", 5)
    assert 'key="extruder" value="3"' in ms


@pytest.mark.parametrize("with_model_settings", [True, False], ids=["settings", "no-settings"])
@pytest.mark.parametrize("slots", list(permutations(range(3), 2)))
def test_filament_map_routes_default_extruder_with_paint(tmp_path, slots, with_model_settings):
    # Regression (GH #233): without model_settings.config the synthesized
    # object extruder was hardcoded to 1 while the paint followed the map.
    p = _prepared(tmp_path, paint=encode_nodes(("L", 3)), with_model_settings=with_model_settings)
    routing = [{"model_filament": f, "tool_index": t} for f, t in enumerate(slots, 1)]
    remap_3mf(p, filament_map=routing)
    with zipfile.ZipFile(p) as z:
        assert z.read("Metadata/project_settings.config") == b"{}"
        pc = re.search(r'paint_color="([^"]+)"', z.read("3D/Objects/o.model").decode()).group(1)
        ms = z.read("Metadata/model_settings.config").decode()
    assert decode_nodes(pc) == ("L", slots[0] + 3)
    assert f'key="extruder" value="{slots[0] + 1}"' in ms


def test_remap_3mf_noop_when_both_none(tmp_path):
    p = _prepared(tmp_path, object_extruder="2")
    before = p.read_bytes()
    remap_3mf(p)
    assert p.read_bytes() == before


def test_remap_3mf_tool_index_leaves_nothing_on_another_tool(tmp_path):
    """One tool prints everything: per-part extruders and painted colours must not pull in others."""
    p = tmp_path / "parts.3mf"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
        z.writestr("3D/Objects/o.model", f'<model><triangle v1="0" paint_color="{encode_nodes(("L", 4))}"/></model>')
        z.writestr("Metadata/model_settings.config",
                   '<?xml version="1.0"?>\n<config><object id="1"><metadata key="extruder" value="1"/>'
                   '<part id="1"><metadata key="extruder" value="3"/><metadata key="name" value="eye"/></part>'
                   '</object></config>')
    remap_3mf(p, tool_index=1)
    with zipfile.ZipFile(p) as z:
        assert z.read("3D/Objects/o.model") == b'<model><triangle v1="0"/></model>'
        ms = z.read("Metadata/model_settings.config").decode("utf-8")
    assert re.findall(r'key="extruder" value="(\d+)"', ms) == ["2"]
    assert 'value="eye"' in ms


@pytest.mark.parametrize("existing", ["", '<metadata name="Application">PrusaSlicer-2.8</metadata>'])
def test_remap_3mf_tags_a_generic_project_so_the_slicer_reads_the_routing(tmp_path, existing):
    p = tmp_path / "generic.3mf"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("3D/3dmodel.model", f'<model>{existing}<resources><object id="1"/></resources></model>')
    remap_3mf(p, tool_index=1)
    with zipfile.ZipFile(p) as z:
        model = z.read("3D/3dmodel.model").decode()
    assert re.findall(r'name="Application">([^<]*)<', model) == ["BambuStudio-02.02.00.00"]


def test_remap_3mf_keeps_the_tag_of_a_bambu_project(tmp_path):
    tagged = '<model><metadata name="Application">BambuStudio-02.08.02.61</metadata><resources/></model>'
    p = tmp_path / "bambu.3mf"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("3D/3dmodel.model", tagged)
    remap_3mf(p, tool_index=1)
    with zipfile.ZipFile(p) as z:
        assert z.read("3D/3dmodel.model").decode() == tagged


def _routed(tmp_path, ms, custom, **routing):
    p = tmp_path / "r.3mf"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("3D/3dmodel.model", "<model><resources/></model>")
        z.writestr("Metadata/model_settings.config", ms)
        z.writestr("Metadata/custom_gcode_per_layer.xml", custom)
    remap_3mf(p, **routing)
    with zipfile.ZipFile(p) as z:
        return (z.read("Metadata/model_settings.config").decode(),
                z.read("Metadata/custom_gcode_per_layer.xml").decode())


_MS = ('<config><object id="1"><metadata key="wall_filament" value="2"/>'
       '<part id="1"><metadata key="extruder" value="2"/><metadata key="support_filament" value="0"/></part>'
       '</object></config>')
_CUSTOM = ('<custom_gcodes_per_layer><plate><layer top_z="1" type="2" extruder="2"/>'
           '<layer top_z="2" type="1" extruder="1"/></plate></custom_gcodes_per_layer>')


def test_remap_3mf_filament_map_reaches_parts_bare_objects_and_layer_changes(tmp_path):
    ms, custom = _routed(tmp_path, _MS, _CUSTOM, filament_map=[
        {"model_filament": 1, "tool_index": 2}, {"model_filament": 2, "tool_index": 3}])
    assert 'key="wall_filament" value="4"' in ms
    assert re.search(r'<part id="1"><metadata key="extruder" value="4"', ms)
    assert 'key="support_filament" value="0"' in ms          # 0 stays "inherit"
    assert 'key="extruder" value="3"' in ms                  # the object with none was on filament 1
    assert re.findall(r'extruder="(\d)"', custom) == ["4", "3"]


def test_remap_3mf_tool_index_drops_other_filament_references(tmp_path):
    ms, custom = _routed(tmp_path, _MS, _CUSTOM, tool_index=1)
    assert "_filament" not in ms
    assert re.findall(r'key="extruder" value="(\d)"', ms) == ["2"]
    assert re.findall(r'type="(\d)"', custom) == ["1"]       # the tool change is gone, the pause stays
