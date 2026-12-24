"""What inside a library file a link, a part name or a project item points at: the whole file, a plate, or an object of a 3MF.

One vocabulary for all of them (`kind` + `ref`), and one place that checks a target against the file it names."""
from __future__ import annotations

import asyncio
from pathlib import Path

from ..models import UploadedFile
from .library_scanner import is_presliced_name
from .library_store import get_library_store, with_local_path

KINDS = ("file", "3mf_plate", "3mf_object")


class TargetError(ValueError):
    """The target can't be saved (the message says why)."""


def is_3mf_model(name: str) -> bool:
    return name.lower().endswith(".3mf") and not is_presliced_name(name)


def object_names(relative_path: str) -> dict[str, str] | None:
    """{object id: name} of a 3MF from the project builder; None when no builder is configured or it can't read the file
    (blocking: reads the artifact)."""
    from .providers.construction import get_project_constructor
    constructor = get_project_constructor()
    if constructor is None:
        return None
    try:
        objects = with_local_path(get_library_store(), relative_path, lambda p: constructor.list_objects(Path(p)), None)
    except Exception:                                   # noqa: BLE001 - an unreadable file only skips the object check
        return None
    return None if objects is None else {o.id: o.name for o in objects}


class TargetResolver:
    """Checks targets and gives them their display label. Keep one per request: it reads each 3MF's objects once."""

    def __init__(self) -> None:
        self._objects: dict[int, dict[str, str] | None] = {}

    async def resolve(self, file: UploadedFile, kind: str, ref: str | None) -> tuple[str, str | None]:
        """`(ref, label)` as stored: ref is '' and label None for a whole file. Raises `TargetError`."""
        name, ref = file.original_filename, (ref or "").strip()
        if kind not in KINDS:
            raise TargetError(f"Unknown target {kind!r}")
        if kind == "file":
            return "", None
        if kind == "3mf_plate":
            if not name.lower().endswith(".3mf"):
                raise TargetError(f"{name} is used whole: only a 3MF has plates and objects")
            plates = {p.get("plate_number") for p in (file.plates or []) if p.get("plate_number") is not None}
            if not (ref.isascii() and ref.isdigit() and int(ref) >= 1) or (plates and int(ref) not in plates):
                raise TargetError(f"{name} has no plate {ref or '(none)'}" + (f" (plates {sorted(plates)})" if plates else ""))
            return str(int(ref)), f"Plate {int(ref)}"
        if not is_3mf_model(name):
            raise TargetError(f"{name} is used whole: only a 3MF has plates and objects")
        if not ref or len(ref) > 64:
            raise TargetError(f"Name the object of {name}")
        if file.id not in self._objects:
            self._objects[file.id] = await asyncio.to_thread(object_names, file.relative_path)
        names = self._objects[file.id]
        if names is not None and ref not in names:
            raise TargetError(f"{name} has no object {ref}")
        return ref, (names or {}).get(ref) or f"Object {ref}"
