"""Object labels + footprints from an OrcaSlicer artifact (BIZ-404), for the plate map.

Laminus forces object labels into every slice (BIZ-407, `docs/laminus-api-for-agents.md` § Object labels), so the
artifact itself carries them:

* Klipper flavor: ``EXCLUDE_OBJECT_DEFINE NAME=<label> CENTER=x,y POLYGON=[[x,y],...]`` near the top of the G-code.
* Marlin flavor: ``M486 A<label>`` definitions, ``M486 S<n>`` before each object's moves; the footprint is the bounding
  rectangle of that object's extrusion moves.
* ``.gcode.3mf``: the plate's ``Metadata/plate_N.gcode`` (as above), else ``Metadata/plate_N.json`` ``bbox_objects``
  (whose names Laminus aligns to the G-code labels); bed from ``Metadata/project_settings.config`` ``printable_area``.
* Plain ``.gcode``: bed from the ``; printable_area = ...`` line of Orca's config block at the end of the file.

Labels are opaque: nothing here interprets them or links them to anything. Owned by the Laminus adapter; core reads it
through `FormatProvider.parse_plate_objects`.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import zipfile
from collections.abc import Iterable

from ..contract import PlateBed, PlateObject, PlateObjects

logger = logging.getLogger(__name__)
_MAX_LABEL = 512                 # the closeout API's label limit: a longer label could never be marked
_MIN_AREA = 1e-6                 # the plate map refuses a footprint with no area

_MAX_MM = 100000.0           # the plate map's coordinate bound
_TAIL_BYTES = 512 * 1024     # Orca's config block (where `printable_area` is) sits at the end of a .gcode
_XML_TEXT = re.compile("[\t\n\r\x20-퟿-�\U00010000-\U0010ffff]+")
_NUM = r"(-?\d+(?:\.\d+)?)"
_XY = re.compile(rf"\b([XY]){_NUM}")
_EXTRUDES = re.compile(r"\bE[0-9.]")
_NAME = re.compile(r"NAME=(\S+)")
_POLYGON = re.compile(r"POLYGON=(\[.*\])")


def _num(v: object) -> float | None:
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return f if abs(f) <= _MAX_MM else None   # also rejects NaN / inf


def _polygon(raw: object) -> tuple[tuple[float, float], ...] | None:
    if not isinstance(raw, list) or len(raw) < 3:
        return None
    pts = []
    for p in raw:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            return None
        x, y = _num(p[0]), _num(p[1])
        if x is None or y is None:
            return None
        pts.append((x, y))
    area = sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1])) / 2
    return tuple(pts) if abs(area) >= _MIN_AREA else None     # degenerate (collinear) points: no footprint


def _rect(b: list[float]) -> tuple[tuple[float, float], ...] | None:
    x0, y0, x1, y1 = b
    if not (x0 < x1 and y0 < y1) or (x1 - x0) * (y1 - y0) < _MIN_AREA:
        return None
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def _scan_gcode(lines: Iterable[str]) -> list[PlateObject]:
    """Objects in definition order. Stops at the first object start once every object has a polygon (Klipper: the
    definitions are all in the header); otherwise reads to the end for the extrusion extents."""
    order: list[str] = []
    polys: dict[str, tuple[tuple[float, float], ...] | None] = {}
    extents: dict[str, list[float]] = {}
    m486: list[str] = []
    repeated = False
    cur: str | None = None
    x = y = None
    for raw in lines:
        line = raw.strip()
        if not line or line[0] == ";":
            continue
        if line.startswith("EXCLUDE_OBJECT_DEFINE"):
            name = _NAME.search(line)
            if name:
                n = name.group(1)
                repeated = repeated or n in polys
                order.append(n)
                poly = _POLYGON.search(line)
                try:
                    polys[n] = _polygon(json.loads(poly.group(1))) if poly else None
                except ValueError:
                    polys[n] = None
            continue
        if line.startswith("EXCLUDE_OBJECT_START"):
            if order and all(polys[n] is not None for n in order):
                break
            m = _NAME.search(line)
            cur = m.group(1) if m else None
            continue
        if line.startswith("EXCLUDE_OBJECT_END"):
            cur = None
            continue
        if line.startswith("M486"):
            a = re.match(r"M486 A(\S.*)", line)
            if a:
                n = a.group(1).strip()
                m486.append(n)
                repeated = repeated or n in polys
                order.append(n)
                polys.setdefault(n, None)
                continue
            s = re.match(r"M486 S(-?\d+)", line)
            if s:
                i = int(s.group(1))
                cur = m486[i] if 0 <= i < len(m486) else None
            continue
        if line[:3] in ("G1 ", "G2 ", "G3 "):
            start = (x, y)
            for ax, v in _XY.findall(line):
                if ax == "X":
                    x = float(v)
                else:
                    y = float(v)
            if cur in polys and x is not None and y is not None and _EXTRUDES.search(line):
                # An extruding move lays plastic from where it starts to where it ends: both count.
                for px, py in (start, (x, y)):
                    if px is None or py is None:
                        continue
                    e = extents.get(cur)
                    extents[cur] = ([px, py, px, py] if e is None else
                                    [min(e[0], px), min(e[1], py), max(e[2], px), max(e[3], py)])
    if repeated:
        return [PlateObject(label=n) for n in order]   # a label defined twice can't be addressed: caller rejects it
    out = []
    for n in order:
        poly = polys[n]
        if poly is None and n in extents:
            poly = _rect(extents[n])
        out.append(PlateObject(label=n, polygon=poly))
    return out


def _bed(printable_area: object) -> PlateBed | None:
    """`printable_area` (["0x0","256x0",...] or "0x0,256x0,...") → the bed, with the slicer origin's offset."""
    items = printable_area.split(",") if isinstance(printable_area, str) else printable_area
    if not isinstance(items, list):
        return None
    pts = []
    for p in items:
        try:
            a, b = str(p).strip().lower().split("x")
        except ValueError:
            continue
        xa, yb = _num(a), _num(b)
        if xa is not None and yb is not None:
            pts.append((xa, yb))
    if len(pts) < 3:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    w, d = max(xs) - min(xs), max(ys) - min(ys)
    if w <= 0 or d <= 0:
        return None
    return PlateBed(width=w, depth=d, origin_x=-min(xs), origin_y=-min(ys))


def _gcode_bed(path: str) -> PlateBed | None:
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - _TAIL_BYTES))
        tail = f.read().decode("utf-8", errors="replace")
    m = None
    for m in re.finditer(r"^;\s*printable_area\s*=\s*(.+)$", tail, re.MULTILINE):
        pass
    return _bed(m.group(1).strip()) if m else None


def _json_objects(z: zipfile.ZipFile, plate: int | None) -> list[PlateObject]:
    names = sorted(n for n in z.namelist() if re.fullmatch(r"Metadata/plate_\d+\.json", n))
    wanted = f"Metadata/plate_{plate}.json"
    if not names:
        return []
    try:
        pj = json.loads(z.read(wanted if wanted in names else names[0]))
    except ValueError:
        return []
    out = []
    for e in pj.get("bbox_objects") or []:
        if not isinstance(e, dict) or not isinstance(e.get("name"), str):
            continue
        b = e.get("bbox")
        nums = [_num(v) for v in b] if isinstance(b, list) and len(b) == 4 else None
        poly = _rect([v for v in nums if v is not None]) if nums and None not in nums else None
        out.append(PlateObject(label=e["name"], polygon=poly))
    return out


def _archive(path: str, plate: int | None) -> tuple[PlateBed | None, list[PlateObject]]:
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        bed = None
        if "Metadata/project_settings.config" in names:
            try:
                bed = _bed(json.loads(z.read("Metadata/project_settings.config")).get("printable_area"))
            except (ValueError, AttributeError):
                bed = None
        gcodes = sorted(n for n in names if n.endswith(".gcode"))
        objs: list[PlateObject] = []
        if gcodes:
            wanted = f"Metadata/plate_{plate}.gcode"
            with z.open(wanted if wanted in gcodes else gcodes[0]) as fh:
                objs = _scan_gcode(io.TextIOWrapper(fh, encoding="utf-8", errors="replace"))
        if not objs:
            objs = _json_objects(z, plate)
    return bed, objs


def parse_plate_objects(path: str, plate: int | None = None) -> PlateObjects | None:
    """The plate's labelled objects, or None when the artifact has none (or unusable ones: a label that repeats or
    isn't plain text can't be addressed)."""
    try:
        if path.lower().endswith(".3mf"):
            bed, objs = _archive(path, plate)
        else:
            with open(path, encoding="utf-8", errors="replace") as fh:
                objs = _scan_gcode(fh)
            bed = _gcode_bed(path) if objs else None
    except Exception:            # noqa: BLE001 - untrusted file (pre-sliced uploads): no plate map, never a failed slice
        logger.warning("Could not read the plate objects of %s", path, exc_info=True)
        return None
    labels = [o.label for o in objs]
    if not objs or len(set(labels)) != len(labels) or not all(
            len(lb) <= _MAX_LABEL and _XML_TEXT.fullmatch(lb) for lb in labels):
        return None
    return PlateObjects(bed=bed, objects=tuple(objs))
