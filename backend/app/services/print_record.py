"""The print record (BIZ-423 §1): what a job printed, frozen when it was sent to a printer.

`capture` builds it inside `mark_printing`'s transaction (the one that records the print start), from rows Themis already holds: the
library file, the slice that was printed (its `GcodeFile.slice_inputs` / `slicer`, or the saved slice), the printer and the slots the
job printed from. It is stored in `jobs.print_record` and never rewritten for that attempt; a later attempt of the same job (a retry)
writes a new record over it, since that is what the printer printed last.

Spool details (name, brand, material, colour, lot, weight before the print) need the inventory provider, which may be remote: provider
I/O never runs in the queue's start transaction. So each inventory-linked slot starts as `spool: {"status": "pending"}`, and the
`job_started.print_record` subscriber (`fill_spools`) reads the spools through the inventory plugin host after the commit and writes
them in once. A pending spool is filled only for the same attempt, and only while still pending: nothing in the record changes after.

Unknown values: every key is always present. Inside a section that applies, `None` means "could not be read" (the UI says Unknown). A
section that does not apply is `None` as a whole: `slicing` for a pre-sliced gcode file (`presliced: true`), `inventory` / `spool` for a
slot not linked to inventory."""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..eventing import EventEnvelope
from ..ids import JobId
from ..models import GcodeFile, Job, JobPrinterConfig, JobSpoolSnapshot, Printer, SlicedVersion, UploadedFile
from . import filament_matching, job_details
from .inventory import provider as inventory_provider
from .inventory import refs
from .library_scanner import is_presliced_file

logger = logging.getLogger(__name__)

SCHEMA = 1
PENDING = "pending"


def _s(v: Any) -> str | None:
    """A recorded text value, or None (unknown) for a blank."""
    if v is None:
        return None
    text = str(v).strip()
    return text or None


def _model_file(f: UploadedFile | None) -> dict[str, Any]:
    return {"id": f.id if f else None, "name": _s(f.original_filename) if f else None,
            "folder": _s(f.folder) if f else None, "content_hash": _s(f.content_hash) if f else None}


def _slicing(gcode: GcodeFile | None, version: SlicedVersion | None, config: JobPrinterConfig | None,
             printer: Printer | None) -> dict[str, Any]:
    inputs = (gcode.slice_inputs if gcode is not None else None) or {}
    slicer = (gcode.slicer if gcode is not None else None) or {}
    filaments = inputs.get("filament_presets")
    if not filaments and config is not None and config.filament_profile:
        filaments = [config.filament_profile]
    if version is not None and not slicer:      # a saved slice printed as-is: its own record of what sliced it
        slicer = {"provider": version.provider_plugin_id, "name": None, "version": version.slicer_version}
    return {
        "printer_profile": _s(inputs.get("machine_preset")) or _s(printer.machine_profile_override if printer else None),
        "process_profile": _s(inputs.get("process_preset"))
                           or _s((config.print_profile if config else None) or (printer.default_process_profile if printer else None)),
        "filament_profiles": [str(p) for p in filaments] if isinstance(filaments, list) else None,
        "slicer": {"provider": _s(slicer.get("provider")) or _s(inputs.get("provider")),
                   "name": _s(slicer.get("name")), "version": _s(slicer.get("version"))},
        "saved_slice_id": version.id if version is not None else None,
    }


def _filaments(config: JobPrinterConfig | None, loaded: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for use in filament_matching.plan_for(config, loaded):
        slot = loaded[use.slot] if 0 <= use.slot < len(loaded) else None
        s = slot if isinstance(slot, dict) else {}
        inv = refs.slot_inventory(s)
        if inv is None and (legacy := refs.slot_spool_ref(s)) is not None:
            inv = {"provider": inventory_provider.provider_id(), "spool_ref": legacy}
        out.append({
            "model_filament": use.model_filament,
            "slot": use.slot,
            "reported": {"type": _s(s.get("type")), "subtype": _s(s.get("subtype")), "color": _s(refs.reported_color(s)),
                         "filament_id": _s(s.get("filament_id")), "name": _s(s.get("name"))},
            "filament_profile": _s(s.get("filament_profile")) or (_s(config.filament_profile) if config else None),
            "inventory": inv,
            "spool": {"status": PENDING} if inv is not None else None,
        })
    return out


async def capture(session: AsyncSession, job: Job, printer: Printer | None, *, sent_at: str, attempt_id: str | None) -> dict[str, Any] | None:
    """The record of `job` being sent to `printer`, or None when it cannot be built (logged: the print start goes on without it)."""
    try:
        config = None
        gcode = None
        if printer is not None:
            config = (await session.execute(select(JobPrinterConfig).where(
                JobPrinterConfig.job_id == job.id, JobPrinterConfig.printer_id == printer.id))).scalars().first()
            gcode = (await session.execute(select(GcodeFile).where(GcodeFile.job_id == job.id, GcodeFile.printer_id == printer.id)
                                           .order_by(GcodeFile.id.desc()).limit(1))).scalar_one_or_none()
        source = await session.get(UploadedFile, job.uploaded_file_id) if job.uploaded_file_id is not None else None
        # The version printed from the cache, else the one this slice was saved as (or linked to, as a duplicate) (BIZ-441).
        saved_id = ((job.slice_cache_info or {}).get("save") or {}).get("sliced_version_id")
        version_id = job.sliced_version_id if job.sliced_version_id is not None else saved_id
        version = await session.get(SlicedVersion, version_id) if isinstance(version_id, int) else None
        presliced = is_presliced_file(source)
        loaded = list((printer.loaded_filaments if printer else None) or [])
        return {
            "record_version": SCHEMA,
            "sent_at": sent_at,
            "attempt_id": attempt_id,
            "model_file": _model_file(source),
            "presliced": presliced,
            "slicing": None if presliced else _slicing(gcode, version, config, printer),
            "printer": {"id": printer.id if printer else None, "name": _s(printer.name) if printer else None},
            "filaments": _filaments(config, loaded),
        }
    except Exception:              # the record must never block the print-start bookkeeping
        logger.exception("Could not build the print record of job %s", job.id)
        return None


# ---- spool details, after the start commit -------------------------------------------------------------------------------------

def _spool_details(spool: Any, pre_weight: float | None) -> dict[str, Any]:
    material = getattr(spool, "material", None)
    return {
        "status": "recorded",
        "name": _s(getattr(spool, "label", None)) or _s(getattr(material, "name", None)),
        "brand": _s(getattr(material, "vendor", None)),
        "material": _s(getattr(material, "material", None)),
        "subtype": _s(getattr(material, "subtype", None)),
        "color": _s(getattr(material, "color_hex", None)),
        "lot": _s(getattr(spool, "lot", None)),
        "weight_before_g": pre_weight,
    }


async def _snapshot_weight(session: AsyncSession, job_id: JobId, provider_id: str, spool_ref: str, attempt_id: str) -> float | None:
    row = (await session.execute(select(JobSpoolSnapshot.pre_weight_g).where(
        JobSpoolSnapshot.job_id == job_id, JobSpoolSnapshot.provider == provider_id, JobSpoolSnapshot.spool_ref == spool_ref,
        JobSpoolSnapshot.attempt_id == attempt_id))).first()
    value: Any = row[0] if row is not None else None
    return float(value) if value is not None else None


def attempt_of(usage_context: Any) -> str | None:
    """The attempt id from a `get_details_in(...)["filament_usage_context"]` result, or None."""
    if not isinstance(usage_context, dict) or usage_context.get("status") != "ok":
        return None
    value: Any = usage_context.get("value")
    attempt: Any = value.get("attempt_id") if isinstance(value, dict) else None
    return str(attempt) if attempt else None


async def fill_spools(factory: Any, job_id: JobId, attempt_id: str | None) -> None:
    """Write the spool details of every pending, inventory-linked slot of `job_id`'s record for `attempt_id`. The provider is called
    with no session open. A spool the provider can't return (unreachable, deleted, another provider than the active one) is
    recorded as unknown, never left pending."""
    async with factory() as session:
        job = await session.get(Job, job_id)
        record = job.print_record if job is not None else None
    if not isinstance(record, dict) or record.get("attempt_id") != attempt_id:
        return
    pending = [(i, f["inventory"]) for i, f in enumerate(record.get("filaments") or [])
               if isinstance(f, dict) and isinstance(f.get("spool"), dict) and f["spool"].get("status") == PENDING
               and isinstance(f.get("inventory"), dict)]
    if not pending:
        return
    active = inventory_provider.provider_id()
    spools: dict[int, Any] = {}
    for i, inv in pending:
        if inv.get("provider") != active:
            continue
        read = await inventory_provider.call("get_spool", str(inv.get("spool_ref")))
        if read.ok and read.value is not None:
            spools[i] = read.value
    async with factory() as session:
        job = await session.get(Job, job_id)
        if job is None or not isinstance(job.print_record, dict) or job.print_record.get("attempt_id") != attempt_id:
            return
        fresh = dict(job.print_record)
        filaments = [dict(f) if isinstance(f, dict) else f for f in fresh.get("filaments") or []]
        for i, inv in pending:
            if i >= len(filaments) or (filaments[i].get("spool") or {}).get("status") != PENDING:
                continue          # filled by a concurrent delivery: the first write stands
            spool = spools.get(i)
            if spool is None:
                filaments[i]["spool"] = {**_spool_details(None, None), "status": "unknown"}
                continue
            pre = await _snapshot_weight(session, job_id, str(inv.get("provider")), str(inv.get("spool_ref")), attempt_id or "")
            remaining: Any = getattr(spool, "remaining_g", None)
            filaments[i]["spool"] = _spool_details(spool, pre if pre is not None else (float(remaining) if remaining is not None else None))
        fresh["filaments"] = filaments
        job.print_record = fresh
        await session.commit()


async def fill_on_start(envelope: EventEnvelope) -> None:
    """`job.started` subscriber: the spool details of the attempt that just started."""
    from ..eventing.hub import hub
    job_id = JobId(int(envelope.entities["job_id"]))
    factory = hub.session_factory
    async with factory() as session:
        context = (await job_details.get_details_in(session, job_id, ["filament_usage_context"], origin="core"))["filament_usage_context"]
    await fill_spools(factory, job_id, attempt_of(context))


def register(hub: Any, *, timeout: float) -> None:
    name = "job_started.print_record"
    if not hub.has_subscriber(name):
        hub.subscribe("job.started", fill_on_start, name=name, timeout=timeout)
