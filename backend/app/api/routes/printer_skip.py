"""Skip objects on an active print (BIZ-396): read the live object states, skip some, record them on the job.

Part of the `printers` routes: registered on the same `router` and imported at the bottom of printers.py. Vendor-neutral: core
hands the plugin the slice's own object labels (`jobs.plate_objects`) and never sees a vendor id. Gated on the
`skip_objects` capability (409 otherwise)."""
from __future__ import annotations

import asyncio

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import require_scope
from ...database import get_session
from ...enums import JobStatus
from ...ids import PrinterId
from ...models import Job
from ...services.abstract_printer_client import AbstractPrinterClient, PrintObjectState, SkipObjectsUnsupported
from ..schemas.skip_objects import PrintObjectsOut, SkipObjectsBody
from . import printers as _printers
from .printer_controls import _require_capability
from .printers import _get_or_404, router

_ACTIVE = (JobStatus.PRINTING, JobStatus.PAUSED)


async def _active_job(session: AsyncSession, printer_id: PrinterId) -> Job | None:
    """The Themis job this printer is printing, if it has an object map (nothing else can be skipped)."""
    job = (await session.execute(
        select(Job).where(Job.assigned_printer_id == printer_id, Job.status.in_(_ACTIVE)).order_by(Job.id.desc()).limit(1)
    )).scalars().first()
    if job is None or not (job.plate_objects or {}).get("objects"):
        return None
    return job


def _objects(job: Job) -> list[dict]:
    return list((job.plate_objects or {}).get("objects") or [])


def _labels(job: Job) -> list[str]:
    return [o["label"] for o in _objects(job)]


async def _states(client: AbstractPrinterClient, labels: list[str]) -> dict[str, PrintObjectState] | None:
    try:
        return await asyncio.to_thread(client.print_object_states, labels)
    except SkipObjectsUnsupported as exc:
        raise HTTPException(409, str(exc)) from exc


def _view(job: Job | None, live: dict[str, PrintObjectState] | None) -> dict:
    if job is None:
        return {"job_id": None, "bed": None, "objects": []}
    recorded = set(job.skipped_objects or [])
    objects = []
    for o in _objects(job):
        state = (live or {}).get(o["label"]) or "unknown"
        if o["label"] in recorded:
            state = "skipped"          # Themis sent it: never offered again, even if the printer stopped reporting it
        objects.append({"label": o["label"], "footprint": o.get("footprint"), "state": state})
    has_map = any(o["footprint"] for o in objects)
    return {"job_id": job.id, "bed": (job.plate_objects or {}).get("bed") if has_map else None, "objects": objects}


@router.get(
    "/{printer_id}/print-objects",
    summary="Objects of the active print and their live state (BIZ-396)",
    response_model=PrintObjectsOut,
    responses={404: {"description": "Printer not found"}, 409: {"description": "This printer can't skip objects"},
               503: {"description": "Printer not connected"}},
    dependencies=[Depends(require_scope("printers:read"))],
)
async def print_objects(printer_id: PrinterId, session: AsyncSession = Depends(get_session)) -> dict:
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "skip_objects", "skipping objects")
    job = await _active_job(session, printer_id)
    live = await _states(client, _labels(job)) if job is not None else None
    return _view(job, live)


@router.post(
    "/{printer_id}/skip-objects",
    summary="Skip objects on the active print; the rest keeps printing (BIZ-396)",
    response_model=PrintObjectsOut,
    responses={404: {"description": "Printer not found"}, 409: {"description": "Can't skip: unsupported, or no active print"},
               422: {"description": "An object is not on this plate, or can't be skipped now"},
               502: {"description": "Printer rejected the command"}, 503: {"description": "Printer not connected"}},
    dependencies=[Depends(require_scope("printers:control"))],
)
async def skip_objects(printer_id: PrinterId, body: SkipObjectsBody, session: AsyncSession = Depends(get_session)) -> dict:
    """Validate every label against the active job's plate and the printer's live states, then send one command. Recorded on the
    job (`skipped_objects`) only once the printer accepted it, so plate closeout starts them as failed."""
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "skip_objects", "skipping objects")
    job = await _active_job(session, printer_id)
    if job is None:
        raise HTTPException(409, "No print with an object map is running on this printer")
    known = set(_labels(job))
    labels = list(dict.fromkeys(body.labels))
    for label in labels:
        if label not in known:
            raise HTTPException(422, f"Object {label!r} is not on this plate")
    live = await _states(client, _labels(job))
    if live is None:
        raise HTTPException(409, "The printer isn't reporting an active print")
    view = {o["label"]: o["state"] for o in _view(job, live)["objects"]}
    for label in labels:
        if view[label] != "printing":
            raise HTTPException(422, f"Object {label!r} can't be skipped: it is {view[label]}")
    try:
        ok = await asyncio.to_thread(client.skip_objects, labels)
    except SkipObjectsUnsupported as exc:
        raise HTTPException(409, str(exc)) from exc
    # Record what the printer now reports skipped, whatever the command returned: a send that failed part-way has still
    # excluded the objects before the failure, and closeout must start those as failed. Objects skipped at the printer
    # itself (its screen, Mainsail) are picked up here too.
    after = await _states(client, _labels(job)) or {}
    now_skipped = {label for label, state in after.items() if state == "skipped"}
    accepted = set(labels) | now_skipped if ok else now_skipped
    if accepted:
        await session.refresh(job)      # merge onto the latest record, not the one read before the printer round trip
        job.skipped_objects = sorted(set(job.skipped_objects or []) | accepted)
        await session.commit()
    if not ok:
        missed = [label for label in labels if label not in now_skipped]
        raise HTTPException(502, f"Printer rejected the command for: {', '.join(missed)}" if missed else "Printer rejected the command")
    return _view(job, after)
