"""Plate closeout on a plate map (BIZ-404): turn what the operator marked on the plate into per-part results, keep the
per-object states with the job, and save a failure snapshot.

Every object of the printed plate (`jobs.plate_objects`, geometry only) is succeeded unless marked: red = `failed`, yellow
= `not_printed`. On a project job each marked object names the part it was (picked by a person at closeout: the only object
→ part link anywhere, recorded as this print's result, never as a mapping); part results are then failed = red picks, did
not print = yellow picks, succeeded = the plate's count minus both. "Whole plate failed" fails every part with no picks.

The snapshot (only when at least one object is red, and the plate has geometry) is `plate_map.render_snapshot_svg` of the
stored geometry in the closeout colours, written to the closeout artifact store under `jobs/<id>/closeout.svg`.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Job
from . import job_history, plate_map
from .artifact_store import ArtifactNotFound, LocalDiskArtifactStore
from .library_store import get_history_store
from ..ids import ProjectItemId

logger = logging.getLogger(__name__)

FAILED = "failed"
NOT_PRINTED = "not_printed"
OK = "ok"
MarkState = Literal["failed", "not_printed"]

# The plate map's states (ids shared with the frontend's closeout dialog).
STATES = [
    {"id": OK, "name": "Succeeded", "color": "#2f9e44"},
    {"id": FAILED, "name": "Failed", "color": "#e03131"},
    {"id": NOT_PRINTED, "name": "Did not print", "color": "#f2c200"},
]


@dataclass
class Mark:
    label: str
    state: str
    project_item_id: ProjectItemId | None = None


@dataclass
class Closeout:
    """What to record: per-part counts (project jobs) and the per-object record kept on the job."""
    failures: dict[int, int] = field(default_factory=dict)
    not_printed: dict[int, int] = field(default_factory=dict)
    record: dict[str, Any] = field(default_factory=dict)


def labels_of(job: Job) -> list[str]:
    return [o["label"] for o in (job.plate_objects or {}).get("objects") or []]


def on_plate(job: Job) -> dict[int, int]:
    return {int(k): int(n) for k, n in json.loads(job.project_item_quantities or "{}").items() if int(n) > 0}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build(job: Job, marks: list[Mark], whole_plate_failed: bool) -> Closeout:
    """Validate the operator's marks against the plate (422 on anything that doesn't fit) and work out the results."""
    labels = labels_of(job)
    skipped = set(job.skipped_objects or [])
    project = job.project_item_quantities is not None
    plate = on_plate(job) if project else {}
    if whole_plate_failed and marks:
        raise HTTPException(422, "'Whole plate failed' marks every object itself: send no objects with it")
    known = set(labels)
    seen: set[str] = set()
    used: dict[int, int] = {}
    out = Closeout()
    for m in marks:
        if m.label not in known:
            raise HTTPException(422, f"Object {m.label!r} is not on this plate")
        if m.label in seen:
            raise HTTPException(422, f"Object {m.label!r} is marked more than once")
        seen.add(m.label)
        if m.state not in (FAILED, NOT_PRINTED):
            raise HTTPException(422, f"Object {m.label!r}: unknown state {m.state!r}")
        if not project:
            if m.project_item_id is not None:
                raise HTTPException(422, "This job has no parts: mark objects without picking a part")
            continue
        if m.project_item_id is None:
            raise HTTPException(422, f"Object {m.label!r}: pick which part it was")
        if m.project_item_id not in plate:
            raise HTTPException(422, f"Part {m.project_item_id} is not on this plate")
        used[m.project_item_id] = used.get(m.project_item_id, 0) + 1
        if used[m.project_item_id] > plate[m.project_item_id]:
            raise HTTPException(422, f"More of part {m.project_item_id} marked than the plate held "
                                     f"({plate[m.project_item_id]})")
        bucket = out.failures if m.state == FAILED else out.not_printed
        bucket[m.project_item_id] = bucket.get(m.project_item_id, 0) + 1
    if whole_plate_failed:
        out.failures = dict(plate)
        objects = {lb: {"state": FAILED, "project_item_id": None, "skipped": lb in skipped} for lb in labels}
    else:
        objects = {m.label: {"state": m.state, "project_item_id": m.project_item_id, "skipped": m.label in skipped}
                   for m in marks}
    out.record = {"objects": objects, "whole_plate_failed": whole_plate_failed, "snapshot": False, "at": _now()}
    return out


# ── snapshot ───────────────────────────────────────────────────────────────────────────────────────────────────────

def store() -> LocalDiskArtifactStore:
    """Closeout snapshots live in the job history store (BIZ-441; blocking API: call from a worker thread)."""
    return get_history_store()


def snapshot_folder(job_id: int) -> str:
    return f"jobs/{job_id}/closeout"


def put_snapshot(job_id: int, data: bytes) -> "job_history.Stored":
    """Append a snapshot for `job_id` (`<n>.svg`, the next free number): an earlier closeout's snapshot is never replaced."""
    folder = snapshot_folder(job_id)
    n = len(list(store().list(folder))) + 1
    info = job_history.put_unique(store(), folder, f"{n}.svg", data)
    assert info.sha256 is not None
    return job_history.Stored(info.key, info.sha256, info.size)


def plate_input(plate_objects: dict | None, record: dict | None) -> dict | None:
    """The plate-map input for stored geometry with the closeout states, or None when there is no geometry."""
    if not plate_objects or not plate_objects.get("objects"):
        return None
    marked = (record or {}).get("objects") or {}
    return {
        "bed": plate_objects.get("bed"),
        "states": STATES,
        "objects": [{"label": o["label"], "state": (marked.get(o["label"]) or {}).get("state", OK), "selectable": False,
                     "footprint": o.get("footprint")} for o in plate_objects["objects"]],
    }


def write_snapshot(job_id: int, plate_objects: dict | None, record: dict) -> dict:
    """When the closeout has a red object and the plate has geometry, add a failure snapshot to the job history (earlier
    ones stay) and return its `snapshot_key` / `snapshot_sha256` with `snapshot: True`; otherwise `{"snapshot": False}`
    (the latest closeout has no failure to show). Blocking: call from a worker thread."""
    plate = plate_input(plate_objects, record)
    red = bool(record.get("whole_plate_failed")) or any(o["state"] == FAILED for o in record.get("objects", {}).values())
    if plate is None or not red:
        return {"snapshot": False}
    svg = plate_map.render_snapshot_svg(plate, id_prefix=f"job{job_id}")
    stored = put_snapshot(job_id, svg.encode("utf-8"))
    return {"snapshot": True, "snapshot_key": stored.key, "snapshot_sha256": stored.sha256}


class SnapshotDamaged(Exception):
    """The stored snapshot's bytes no longer match the hash recorded when it was saved."""


def read_snapshot(job_id: int, closeout: dict | None) -> bytes | None:
    """The latest closeout's snapshot, checked against its saved hash (`SnapshotDamaged` on a mismatch), or None.
    Blocking: call from a worker thread."""
    closeout = closeout or {}
    key = closeout.get("snapshot_key")
    if not closeout.get("snapshot") or not key or not str(key).startswith(f"{snapshot_folder(job_id)}/"):
        return None
    try:
        with store().open(key) as fh:
            data = fh.read()
    except ArtifactNotFound:
        return None
    if hashlib.sha256(data).hexdigest() != closeout.get("snapshot_sha256"):
        raise SnapshotDamaged(key)
    return data


async def record(session: AsyncSession, job: Job, printer_id: int | None, marks: list[Mark],
                 whole_plate_failed: bool) -> dict | None:
    """Validate and record a closeout on `job` (caller commits, then requeues `recorded["requeue"]` like any print result).
    Project jobs get per-part results through `print_results.record_and_restore`; a job with no parts only keeps the
    per-object record. Returns record_and_restore's result, or None for a job with no parts."""
    from . import print_results
    out = build(job, marks, whole_plate_failed)
    recorded = None
    if job.project_item_quantities is not None:
        recorded = await print_results.record_and_restore(session, job, printer_id, out.failures, not_printed=out.not_printed)
    try:
        out.record.update(await asyncio.to_thread(write_snapshot, job.id, job.plate_objects, out.record))
    except Exception:      # noqa: BLE001 - a picture that can't be drawn or saved must never block the results
        logger.exception("Saving the closeout snapshot of job %s failed", job.id)
        out.record["snapshot"] = False
    job.plate_closeout = out.record
    return recorded


async def describe(session: AsyncSession, job: Job) -> dict:
    """What the closeout dialog needs about `job`: its parts (project jobs) and its plate (bed + objects, skipped ones
    starting red). The caller adds `test_print_waiver_id`."""
    from ..enums import JobStatus
    from ..models import ProjectItem, UploadedFile
    project = job.project_item_quantities is not None
    parts = []
    for item_id, qty in (on_plate(job) if project else {}).items():
        item = await session.get(ProjectItem, item_id)
        if item is None:
            continue
        f = await session.get(UploadedFile, item.file_id)
        parts.append({"project_item_id": item.id, "file_name": f.original_filename if f else f"[file {item.file_id}]",
                      "quantity": qty})
    geo = job.plate_objects or {}
    skipped = set(job.skipped_objects or [])
    objects = [{"label": o["label"], "footprint": o.get("footprint"), "skipped": o["label"] in skipped,
                "state": FAILED if o["label"] in skipped else OK} for o in geo.get("objects") or []]
    has_map = any(o["footprint"] for o in objects)
    return {"job_id": job.id, "project_id": job.project_id, "parts": parts, "test_print_waiver_id": None,
            "print_failed": job.status == JobStatus.FAILED, "project_job": project,
            "bed": geo.get("bed") if has_map else None, "objects": objects}


NOTHING = {"job_id": None, "project_id": None, "parts": [], "test_print_waiver_id": None, "print_failed": False,
           "project_job": False, "bed": None, "objects": []}
