from __future__ import annotations
import asyncio
import itertools
import json
import logging
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from collections.abc import Set as AbstractSet
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, cast

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..database import rows_affected
from ..models import (
    AvailabilitySchedule,
    GcodeFile,
    Job,
    JobPrinterConfig,
    Printer,
    Project,
    QueueConfig,
    SlicedVersion,
    UploadedFile,
)
from .library_scanner import is_presliced_file
from .print_artifacts import required_output
from .printer_manager import PrinterManager
from .providers.slicing import effective_provider_id, get_format_provider, slicing_provider_for
from .slice_resolution import PrinterView, resolve_slicing
from .providers.contract import CancelToken, NothingFits, ProjectConstructor
from .slicer_service import DEFAULT_BED_MM, SliceRequest, SlicerService, slice_side_mapping
from . import gcode_eligibility, model_targets, slicer_profiles, part_waivers
from . import completion_events, slice_cache
from . import filament_matching, planned_printer, pools, bed_requirement, schedules, timeblocks  # noqa: F401 -- patch points (_qe.<name>)
from .filament_matching import SlotUse
from .library_store import get_library_store
from .notify import notify
from . import webhook_service
from . import power_budget, printer_holds
from ..plugins.host import plugin_host

# The engine's method groups live in app/services/queue/ (one mixin per concern; see its README).
from .queue.estimates import EstimatesMixin
from .queue.liveness import LivenessMixin
from .queue.slicing import SlicingMixin
from .queue.printing import PrintingMixin
from .queue.events import EventsMixin
from .queue import dispatch_rules, preference
from ..enums import JobStatus
from ..ids import GroupId, JobId, PrinterId
from ..models import ProjectGroup

# Collaborators the mixins call as `_qe.<name>` rather than importing themselves: tests swap them out on THIS module
# (`patch("app.services.queue_engine.notify")`), so this is the one place they are looked up.
_PATCH_POINTS = (get_library_store, notify, webhook_service, slicing_provider_for, get_format_provider, resolve_slicing, plugin_host)

logger = logging.getLogger(__name__)
POOL_RETRY_DROPPED_S = 900.0     # a pool plate dropped before printing: its parts are not re-packed for that printer this long
POOL_BACKOFF_S = 60.0            # BIZ-362: after a pool pack error, the pool is skipped this long
_monotonic = time.monotonic


_DEFAULT_CHECK_MINUTES = 5
_HEATING_POLL_SECONDS = 15.0        # BIZ-412: how often a heating printer is re-checked while it holds a power slot


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slot_for_config(config: Any, loaded: list[dict[str, Any]], conflicts: AbstractSet[int] = frozenset(), plan: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """The loaded slot this config prints with (its first colour's): the stored claim-time `plan` when given, else the pinned
    tool slot or the first slot satisfying the ask (filament_matching). None when nothing qualifies."""
    if plan is None and isinstance(getattr(config, "slot_plan", None), list):
        plan = config.slot_plan                           # the slots chosen when a printer claimed the job
    return filament_matching.slot_for_config(config, loaded, conflicts, plan)


def _effective_tool_index(config: JobPrinterConfig, loaded: list[dict[str, Any]], plan: list[SlotUse], printer_type: str | None = None) -> int | None:
    from .printer_client_factory import client_class
    cls = client_class(printer_type)
    return cls.slice_tool_for_position(config.tool_index, plan, loaded, bool(config.filament_map)) if cls else None


def _filament_selection(plan: list[SlotUse], loaded: list[dict[str, Any]]) -> dict[str, Any]:
    return {"slot_plan": filament_matching.plan_to_json(plan), "loaded_filaments": loaded}


def effective_process_profile(config: Any, printer: Printer | None) -> str:
    """The process preset a config slices with: its own, else ("Printer default" = "") the printer's default (BIZ-358)."""
    return ((config.print_profile if config else "") or (printer.default_process_profile if printer else "") or "")


def missing_process_reason(source_file: UploadedFile | None, config: Any, printer: Printer) -> str | None:
    """Why `config` can't be sliced on `printer` for want of a process profile, or None. Pre-sliced files need none."""
    if is_presliced_file(source_file) or effective_process_profile(config, printer):
        return None
    return (f"{printer.name} has no default process profile: set one on the printer (Fleet → Edit printer) or choose a "
            "process profile for this job")


def _slice_params(job: Job | None, config: JobPrinterConfig | None, printer: Printer | None, uploaded_file: UploadedFile | None, machine_preset: str | None = None, plan: list[SlotUse] | None = None) -> dict[str, Any]:
    """What a slice of `job` on `printer` is built from, read off the ORM rows so it outlives the session. Dispatch and
    the claim-time cache check (BIZ-201) both build their SliceRequest from this, so they agree on the cache key."""
    loaded = (printer.loaded_filaments if printer else None) or []
    plan = filament_matching.plan_for(config, loaded) if plan is None else plan
    slot = filament_matching.slot_for_config(config, loaded, plan=filament_matching.plan_to_json(plan)) if config and plan else None
    return {
        "source_key": uploaded_file.relative_path if uploaded_file else None,
        "original_filename": uploaded_file.original_filename if uploaded_file else None,
        "nozzle_sizes_mm": tuple(t["nozzle_mm"] for t in (getattr(printer, "topology", None) or {}).get("tools", [])) if printer else (),
        "machine_preset": machine_preset if printer else None,   # resolved from the model mapping + nozzle variant (BIZ-294)
        "build_plate_type": printer.build_plate_type if printer else None,
        "loaded": loaded,
        "print_profile": effective_process_profile(config, printer) if config else None,
        "filament_profile_override": config.filament_profile if config else None,
        "filament_profile_map": {e["model_filament"]:e["filament_profile"] for e in (getattr(config,"filament_map",None) or [])
                                 if e.get("model_filament") and e.get("filament_profile")},
        "filament_color": (slot or {}).get("color") or (config.ask_color if config else None),    # preview only: what is actually loaded
        # Filament profile: job-level config takes priority; the matched slot's preset (the operator's per-slot choice) is the fallback.
        "filament_profile": (config.filament_profile if config else None) or (slot or {}).get("filament_profile") or None,
        # A pinned tool, else (tool-changer printers, where the 3MF is routed at slice time) the one slot the ask matched, so what is
        # sliced, printed and deducted is the slot the claim chose.
        "tool_index": _effective_tool_index(config, loaded, plan, printer.printer_type if printer else None) if config else None,
        # The slicer's routing: model colour -> slot, resolved at claim time (the asks that produced it stay out of the cache key).
        "filament_map": filament_matching.resolved_filament_map(config, plan) if config else None,
        "slot_plan": plan,
        # The job's input (the job's overrides, then its per-target config's) wins over the project file's own preset changes, which
        # win over the printer's overrides; the provider does that merge (SliceSettings.printer_overrides < file < overrides).
        "overrides": {**((job.overrides or {}) if job else {}), **(getattr(config,"overrides",None) or {})},
        "printer_overrides": dict((printer.slice_overrides or {}) if printer else {}),
        "slicer_version": (getattr(printer, "pinned_slicer_version", None) or None) if printer else None,
        "preferred_slicer": printer.preferred_slicer_plugin_id if printer else None,
        "printer_type": printer.printer_type if printer else "",
        "model_uuid": printer.model_uuid if printer else None,
        "bed_mm": (float(printer.bed_x_mm or DEFAULT_BED_MM[0]), float(printer.bed_y_mm or DEFAULT_BED_MM[1]), DEFAULT_BED_MM[2])
                  if printer else None,
    }


def build_slice_request(job_id: JobId, printer_id: PrinterId, plate_number: int,
                   p: dict[str, Any], client: Any, provider_id: str | None = None) -> tuple[SliceRequest, list[dict[str, Any]] | None]:
    """The production SliceRequest for `p` (see `_slice_params`) plus the RESOLVED filament map (slot indices —
    part of the cache key)."""
    # Meaningful, unique artifact name; the printer decides its output format.
    stem = os.path.splitext(os.path.basename(p["original_filename"] or "model"))[0]
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("_") or "model"
    file_base = f"{safe}_p{plate_number}_j{job_id}"
    output_kind = required_output(p.get("printer_type"))

    loaded = p["loaded"]
    tool_index = p["tool_index"]
    filament_map = p["filament_map"]                                   # already resolved to slots at claim time

    provider_id = provider_id or effective_provider_id(p.get('preferred_slicer'))
    slice_tool, slice_map = slice_side_mapping(client, tool_index, filament_map)

    multi_presets: list = []
    if filament_map:
        indices = [entry.get("model_filament") for entry in filament_map]
        if any(type(index) is not int or index < 1 for index in indices) or len(set(indices)) != len(indices):
            raise ValueError("Filament mapping requires a unique positive model filament number for every entry")
        override = p.get("filament_profile_override")
        by_model = p.get("filament_profile_map") or {}
        for entry in filament_map:
            tool = entry["tool_index"]
            if not by_model.get(entry["model_filament"]) and not override and not loaded[tool].get("filament_profile"):
                raise ValueError(f"Filament {entry['model_filament']} matched T{tool}, but that tool has no filament profile")
        # Presets are indexed by physical tool after remapping. Never compact away an empty tool:
        # that would give T2 the profile of T3. Unused tools may borrow the first matched profile.
        fallback = p["filament_profile"]
        if slice_map:
            multi_presets = [override or s.get("filament_profile") or fallback for s in loaded]
            by_tool = {}
            for entry in filament_map:
                profile = by_model.get(entry["model_filament"]) or override or loaded[entry["tool_index"]].get("filament_profile")
                tool = entry["tool_index"]
                if tool in by_tool and by_tool[tool] != profile:
                    raise ValueError("One physical tool cannot use conflicting model filament presets")
                by_tool[tool] = profile
                multi_presets[tool] = profile
        else:
            # AMS printers do not rewrite the source: the slicer's profiles stay in model-filament
            # order. The physical slot mapping is realized later by start_print's AMS tray list.
            ordered = sorted(filament_map, key=lambda e: e["model_filament"])
            if [e["model_filament"] for e in ordered] != list(range(1, len(ordered) + 1)):
                raise ValueError("Filament mapping must include every model filament in order")
            multi_presets = [by_model.get(e["model_filament"]) or override or loaded[e["tool_index"]].get("filament_profile") for e in ordered]
    single_presets = [filament_profile] if (filament_profile := p["filament_profile"]) else []
    if single_presets and slice_tool:
        # Presets are indexed by tool: with only one, the slicer prints the objects routed to T<n> with T0.
        single_presets *= slice_tool + 1
    plate_config = {"curr_bed_type": p["build_plate_type"]} if p["build_plate_type"] else {}
    plate_config.update(p["overrides"])  # the job's overrides; the printer's travel separately (lowest precedence)
    filament_profile, filament_color = p["filament_profile"], p["filament_color"]
    req = SliceRequest(
        job_id=job_id,
        source_3mf="",
        source_key=p["source_key"],
        plate_number=plate_number,
        machine_preset=p["machine_preset"],
        process_preset=p["print_profile"],
        filament_presets=multi_presets if filament_map else single_presets,
        filament_colours=[filament_color] if filament_color else [],
        output_kind=output_kind,
        artifact_basename=file_base,
        model_uuid=p.get("model_uuid"),
        nozzle_sizes_mm=tuple(p.get("nozzle_sizes_mm") or ()),
        extra_config=plate_config,
        printer_overrides=dict(p.get("printer_overrides") or {}),
        slicer_version=p.get("slicer_version"),
        provider_id=provider_id,
        tool_index=slice_tool,
        filament_map=slice_map,
        **({"bed_mm": p["bed_mm"]} if p.get("bed_mm") else {}),
    )
    return req, filament_map


def _notification_content(
    event: str, job_id: JobId, file_name: str, printer_name: str | None, reason: str | None, origin: str | None = None
) -> tuple[str, str]:
    """Build a plain, human-readable (title, message) pair for a job event.
    No templating engine, no config-driven customization — basic per-event
    text, mirroring the fixed shape of the built-in notification channels. A plugin's report is prefixed with its id
    (`bambu: ...`) so the reader knows who said it; core's own events read as before."""
    title, message = _notification_text(event, job_id, file_name, printer_name, reason)
    return title, (f"{origin}: {message}" if origin and origin != "core" else message)


def _notification_text(event: str, job_id: JobId, file_name: str, printer_name: str | None, reason: str | None) -> tuple[str, str]:
    if event == "job.complete":
        title = "Themis: job complete"
        if printer_name:
            message = f"{file_name} finished printing on {printer_name}."
        else:
            message = f"{file_name} finished printing."
        return title, message
    if event == "job.failed":
        title = "Themis: job failed"
        if printer_name:
            message = f"{file_name} failed on {printer_name}"
        else:
            message = f"{file_name} failed"
        if reason:
            message = f"{message}: {reason}"
        else:
            message = f"{message}."
        return title, message
    if event == "job.blocked":
        title = "Themis: job blocked"
        if reason:
            message = f"{file_name} is blocked: {reason}"
        else:
            message = f"{file_name} is blocked."
        return title, message
    return f"Themis: {event}", f"{file_name} ({event})"


# Marks a `blocked` job the unmatched-job sweep owns: it re-checks only these, and releases them when a match appears.
NO_MATCH_PREFIX = "no eligible printer"


_UNSET: Any = object()          # "not computed for this cycle"

class QueueEngine(EstimatesMixin, LivenessMixin, SlicingMixin, PrintingMixin, EventsMixin):
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        printer_manager: PrinterManager,
        slicer_service: SlicerService,
        broadcast_cb: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        self._factory = session_factory
        self._mgr = printer_manager
        self._slicer = slicer_service
        self._broadcast_cb = broadcast_cb
        self._event = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="slicer")
        self._slice_queue: asyncio.PriorityQueue[tuple[int, int, Coroutine[Any, Any, None]]] = asyncio.PriorityQueue()
        self._slice_seq: itertools.count[int] = itertools.count()
        # In-flight production slices: job id -> (printer id, token). Job cancel and printer stop set the token (BIZ-295).
        self._slice_cancels: dict[int, tuple[int, CancelToken]] = {}
        # Jobs whose current upload attempt has sent the start command: cancelling any other `uploading` job must not stop its printer,
        # which may be running something else. In memory only: startup requeues every `uploading` job.
        self.start_sent: set[int] = set()
        self._slice_worker_task: asyncio.Task | None = None
        self._estimate_tasks: set[asyncio.Task[None]] = set()
        # BIZ-362 pools: group id -> printer it is packing for (one pack per pool at a time), group id -> monotonic time its
        # error backoff ends, (group id, printer id) -> the parts that printer was offered when nothing fitted its bed.
        self._pool_busy: dict[int, int] = {}
        # BIZ-402: the priority timeblock and the jobs found long, worked out once per `_process_queue` cycle (not per printer).
        self._cycle_block: Any = _UNSET
        self._cycle_long: dict[int, bool] = {}
        self._pool_backoff: dict[int, float] = {}
        self._pool_nofit: dict[tuple[int, int], tuple] = {}
        # (group id, printer id) -> (item ids of plates that could not be sliced / started there, monotonic time they may be tried again)
        self._pool_dropped: dict[tuple[int, int], tuple[frozenset, float]] = {}
        self._pool_tasks: set[asyncio.Task] = set()
        # Slice-and-print, upload-and-print and notification tasks in flight (see _spawn). stop() cancels and awaits them.
        self._job_tasks: set[asyncio.Task[Any]] = set()
        completion_events.bind_engine(self)      # the `job_complete.notices` subscriber sends through the engine that was last built

    def _spawn(self, coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task[Any]:
        """Start a fire-and-forget task and keep it referenced until it is done. The event loop holds tasks only weakly,
        so one nobody else references can be garbage-collected mid-run: a print that silently never starts."""
        task = asyncio.create_task(coro, name=name)
        self._job_tasks.add(task)
        task.add_done_callback(self._job_tasks.discard)
        return task

    async def cancel_job_tasks(self) -> None:
        """Cancel every task _spawn started and wait until each has unwound (shutdown, and test teardown: a task left
        pending on the engine outlives its event loop and is torn down later, inside whatever is running then)."""
        tasks = [t for t in self._job_tasks if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _slice_worker(self) -> None:
        while True:
            priority, _seq, coro = await self._slice_queue.get()
            try:
                await coro
            # CancelledError (BaseException) propagates unimpeded — do not broaden this catch
            except Exception:
                logger.exception("Slice worker: unhandled exception in queued coro")
            finally:
                self._slice_queue.task_done()


    def cancel_slice(self, *, job_id: JobId | None = None, printer_id: PrinterId | None = None) -> list[int]:
        """Ask the in-flight production slice(s) of `job_id`, or running for `printer_id`, to stop (BIZ-295: job cancel and printer
        stop). The provider abandons the slice and the dispatch ends without failing the job. Returns the affected job ids."""
        hits = [jid for jid, (pid, _) in getattr(self, "_slice_cancels", {}).items()
                if (job_id is not None and jid == job_id) or (printer_id is not None and pid == printer_id)]
        for jid in hits:
            self._slice_cancels[jid][1].cancel()
        return hits

    def wake(self) -> None:
        event = getattr(self, "_event", None)          # the module singleton is built uninitialised until the app starts
        if event is not None:
            event.set()

    async def start(self) -> None:
        # Sweep stale estimate gcode from a prior run so we don't serve stale data.
        estimate_gcode_dir = self._slicer._data_dir / "gcode_estimates"
        await asyncio.to_thread(shutil.rmtree, estimate_gcode_dir, ignore_errors=True)

        # slicing and uploading are non-resumable transient states — reset them to
        # queued immediately so they re-enter the queue on this boot.
        async with self._factory() as session:
            result = await session.execute(
                select(Job).where(Job.status.in_([JobStatus.SLICING, JobStatus.UPLOADING]))
            )
            orphans = result.scalars().all()
            for job in orphans:
                job.status = JobStatus.QUEUED
                job.assigned_printer_id = None
            if orphans:
                await session.commit()
                for job in orphans:
                    if self._broadcast_cb:
                        await self._broadcast_cb("job_updated", {"job_id": job.id})

        # "sliced" jobs park gcode on disk between queue cycles; re-queue only if
        # the file has been deleted (e.g. data volume wiped between restarts).
        async with self._factory() as session:
            sliced_result = await session.execute(
                select(Job, GcodeFile)
                .join(GcodeFile, and_(GcodeFile.job_id == Job.id))
                .where(Job.status == JobStatus.SLICED)
            )
            stale = [(j, g) for j, g in sliced_result.all() if not os.path.exists(g.path)]
            for job, gcode in stale:
                await session.delete(gcode)
                job.status = JobStatus.QUEUED
                job.assigned_printer_id = None
                job.updated_at = _now()
            if stale:
                await session.commit()
                for job, _ in stale:
                    if self._broadcast_cb:
                        await self._broadcast_cb("job_updated", {"job_id": job.id})

        # Reset any estimate_status='pending' left from a prior unclean shutdown.
        from sqlalchemy import text as _text
        async with self._factory() as session:
            await session.execute(
                _text("UPDATE jobs SET estimate_status=NULL WHERE estimate_status='pending'")
            )
            await session.commit()

        self._slice_worker_task = asyncio.create_task(
            self._slice_worker(), name="slice_worker"
        )
        self._task = asyncio.create_task(self._loop(), name="queue_engine")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._slice_worker_task:
            self._slice_worker_task.cancel()
            await asyncio.gather(self._slice_worker_task, return_exceptions=True)
        while not self._slice_queue.empty():                 # slices nobody will run now: close them, or Python warns they were never awaited
            self._slice_queue.get_nowait()[2].close()
            self._slice_queue.task_done()
        for t in list(self._estimate_tasks) + list(self._pool_tasks):
            t.cancel()
        if self._pool_tasks:
            await asyncio.gather(*self._pool_tasks, return_exceptions=True)
        if self._estimate_tasks:
            await asyncio.gather(*self._estimate_tasks, return_exceptions=True)
        await self.cancel_job_tasks()
        self._executor.shutdown(wait=False)

    async def _loop(self) -> None:
        while True:
            self._event.clear()
            try:
                await self._process_queue()
            except Exception:
                logger.exception("Queue engine error in _process_queue")
            # Wake on an explicit event (new job, print complete, ...) OR after the
            # configurable check interval, whichever comes first.
            interval = await self._check_interval_seconds()
            interval = min(interval, await self._seconds_until_next_schedule(), await self._seconds_until_next_availability_event())
            dead_wait = self._mgr.seconds_until_next_dead(await self._dead_after_minutes())
            if isinstance(dead_wait, (int, float)):
                interval = min(interval, dead_wait)           # a printer crossing its offline cutoff is acted on when it happens
            if power_budget.heating_ids():
                interval = min(interval, _HEATING_POLL_SECONDS)   # BIZ-412: notice a finished heat-up soon, so the next start goes
            try:
                await asyncio.wait_for(self._event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass  # periodic availability re-check

    async def _seconds_until_next_schedule(self) -> float:
        """Seconds until the earliest future `not_before` of a waiting job (inf if none), so a scheduled job
        starts on time instead of at the next periodic check. Floor of 1s avoids a hot loop."""
        try:
            async with self._factory() as session:
                nxt = (await session.execute(
                    select(func.min(Job.not_before)).where(
                        Job.status.in_([JobStatus.QUEUED, JobStatus.BLOCKED, JobStatus.SLICED]), Job.not_before > _now())
                )).scalar()
            if nxt:
                delta = (datetime.fromisoformat(nxt) - datetime.now(timezone.utc)).total_seconds()
                return max(1.0, delta)
        except Exception:
            logger.exception("Failed to read next scheduled start")
        return float("inf")

    async def _scheduled_printers(self, session: AsyncSession) -> list[tuple[Printer, AvailabilitySchedule]]:
        rows = await session.execute(
            select(Printer, AvailabilitySchedule).join(AvailabilitySchedule, AvailabilitySchedule.id == Printer.schedule_id)
            .where(Printer.schedule_paused.is_(False)))
        return [(p, s) for p, s in rows.all()]

    async def _availability_pass(self) -> None:
        """BIZ-403: fire each scheduled printer's due availability event (switch its queue on/off), catching up events missed
        while Themis was down: only the latest one since the last applied event matters (they alternate). Each write is
        conditional on the row still being what was read, so a person pausing or re-assigning the printer meanwhile wins."""
        now = schedules.utcnow()
        async with self._factory() as session:
            tz = await schedules.themis_zone(session)
            for printer, schedule in await self._scheduled_printers(session):
                seen = printer.schedule_last_event_at
                values: dict[str, object] = {"schedule_last_event_at": now.isoformat()}
                event = None
                if seen is not None:                                 # None: never attached through the API, start from now
                    event = schedules.latest_event(schedule, tz, datetime.fromisoformat(seen), now)
                    if event is None:
                        continue
                    values = {"schedule_last_event_at": event.at.isoformat(),
                              **(schedules.event_values(printer, schedule, event.queue_on) or {})}
                where = [Printer.id == printer.id, Printer.schedule_id == schedule.id, Printer.schedule_paused.is_(False),
                         Printer.schedule_last_event_at.is_(None) if seen is None else Printer.schedule_last_event_at == seen]
                if "queue_on" in values:
                    where.append(Printer.queue_on.is_(printer.queue_on))
                    where.append(Printer.queue_paused_reason.is_(None) if printer.queue_paused_reason is None
                                 else Printer.queue_paused_reason == printer.queue_paused_reason)
                applied = rows_affected(await session.execute(update(Printer).where(*where).values(**values)))
                if applied and event is not None and "queue_on" in values:
                    logger.info("Printer %s queue %s by schedule %r", printer.id, "on" if event.queue_on else "off", schedule.name)
            await session.commit()

    async def _seconds_until_next_availability_event(self) -> float:
        """Seconds until the next schedule event of any scheduled, unpaused printer, so it fires on time (floor 1s)."""
        try:
            async with self._factory() as session:
                tz = await schedules.themis_zone(session)
                now = schedules.utcnow()
                pairs = await self._scheduled_printers(session)
                if pairs:
                    nxt = min(schedules.next_event(s, tz, now).at for _, s in pairs)
                    return max(1.0, (nxt - now).total_seconds())
        except Exception:
            logger.exception("Failed to read the next availability event")
        return float("inf")

    async def _check_interval_seconds(self) -> float:
        minutes = _DEFAULT_CHECK_MINUTES
        try:
            async with self._factory() as session:
                cfg = await session.get(QueueConfig, 1)
                if cfg is not None:
                    minutes = cfg.check_interval_minutes
        except Exception:
            logger.exception("Failed to read queue check interval; using default")
        return max(1, minutes) * 60.0

    async def _process_queue(self) -> None:
        try:
            await self._availability_pass()
        except Exception:
            logger.exception("Queue engine error applying availability schedules")
        try:
            async with self._factory() as session:
                self._cycle_block, self._cycle_long = await timeblocks.current(session), {}
        except Exception:
            logger.exception("Failed to read priority timeblocks")
            self._cycle_block, self._cycle_long = None, {}
        try:
            await self._process_queue_cycle()
        finally:
            self._cycle_block = _UNSET

    async def _is_boosted(self, session: AsyncSession, job: Job, block: Any) -> bool:
        if job.id not in self._cycle_long:
            self._cycle_long[job.id] = await timeblocks.is_long(session, job, block)
        return self._cycle_long[job.id]

    async def _process_queue_cycle(self) -> None:
        await self._liveness_pass()
        await self._reconcile_printing_jobs()
        all_ids = sorted(self._mgr.get_all_printer_ids())
        await self._hold_pass(all_ids)
        ready_set = {pid for pid in all_ids if self._mgr.is_printer_ready(pid)}
        # BIZ-413/414: a held printer claims and starts nothing (slice-ahead included); a slice already running finishes and
        # waits as `sliced` (dispatch re-checks the hold before upload).
        printer_rows: dict[PrinterId, Printer] = {}
        power = power_budget.Budget()
        try:
            async with self._factory() as session:
                printer_rows = {p.id: p for p in (await session.execute(select(Printer).where(Printer.id.in_(all_ids)))).scalars()}
                held = set(await printer_holds.reasons(session, list(printer_rows.values())))
                power = await power_budget.budget(session)
        except Exception:
            logger.exception("Queue engine error reading printer holds")
            held = set()
        # BIZ-412: end finished heat-ups, then a ready printer with no free heating slot starts nothing (it may still slice).
        power_budget.refresh(self._mgr, power)
        power_budget.clear_waiting()
        # Ready printers: resume pre-sliced gcode if available, else claim and slice.
        # Each printer is isolated in its own try/except — a poisoned job (e.g.
        # malformed stored data) must not stall printers processed after it.
        for printer_id in sorted(ready_set):
            try:
                async with self._factory() as session:
                    printer = await session.get(Printer, printer_id)
                    if printer is not None and schedules.is_off_schedule(printer) and not printer.awaiting_plate_clear:
                        # BIZ-403: outside its schedule a printer starts nothing, but slices its next job just before its start
                        if printer_id not in held and await schedules.slice_ahead_due(session, printer) \
                                and not await self._has_pending_sliced_job(session, printer_id):
                            await self._try_claim_for_printer(session, printer_id, slice_only=True)
                        continue
                    if printer is None or not printer.queue_on or printer.awaiting_plate_clear:
                        continue
                    if printer_id in held:
                        continue
                    if dispatch_rules.plugin_exclusion(self._mgr, printer_id):
                        continue                  # BIZ-411: the printer's plugin objects (shown by the dispatch explainer)
                    if not power_budget.slot_free(printer_id, printer_rows, power):
                        await self._wait_for_power(session, printer_id)
                        continue
                    if not await self._try_resume_sliced_job(session, printer_id):
                        await self._try_claim_for_printer(session, printer_id)
            except Exception:
                logger.exception("Queue engine error processing printer %s", printer_id)
        # Offline printers: run the slice step now so gcode is ready when they come online.
        for printer_id in sorted(pid for pid in all_ids if pid not in ready_set and pid not in held):
            try:
                async with self._factory() as session:
                    if not await self._has_pending_sliced_job(session, printer_id):
                        await self._try_claim_for_printer(session, printer_id, slice_only=True)
            except Exception:
                logger.exception("Queue engine error processing printer %s", printer_id)
        try:
            await self._sweep_unmatched_jobs()
        except Exception:
            logger.exception("Queue engine error sweeping unmatched jobs")


    async def _wait_for_power(self, session: AsyncSession, printer_id: PrinterId) -> None:
        """BIZ-412: no heating slot for this printer. Its next sliced job shows as waiting; with none, slice one ahead."""
        job_id = (await session.execute(
            select(Job.id).join(GcodeFile, and_(GcodeFile.job_id == Job.id, GcodeFile.printer_id == printer_id))
            .where(Job.status == JobStatus.SLICED, Job.warning_held.is_(False))
            .order_by(Job.queue_position.asc()).limit(1))).scalar()
        if job_id is not None:
            power_budget.mark_waiting(job_id)
        else:
            await self._try_claim_for_printer(session, printer_id, slice_only=True)

    async def _try_claim_for_printer(self, session: AsyncSession, printer_id: PrinterId, slice_only: bool = False) -> None:
        printer = await session.get(Printer, printer_id)
        if printer is None or not (printer.queue_on or (slice_only and schedules.is_off_schedule(printer))) \
                or not printer.configured or printer.topology is None or printer.topology_error:
            return                   # BIZ-369: only a printer a connection has confirmed takes work
        if printer_id in self._pool_busy.values():
            return                   # BIZ-362: its pool plate is being packed; it claims that plate next

        # "Any printer of this model" jobs: keep this printer's materialized configs current before looking.
        await model_targets.sync_targets_for_printer(session, printer)
        await session.commit()

        # The FIRST queue item that lists this printer as compatible AND whose filament this printer can supply — head of line.
        # A job whose filament this printer can't supply is skipped (it stays queued, never blocked or failed for that: loading
        # the right filament makes it claimable on the next cycle, and the job detail says why it doesn't match). Blocked jobs
        # are re-evaluated (fixing the cause unblocks them).
        stmt = (
            select(Job, JobPrinterConfig)
            .join(
                JobPrinterConfig,
                and_(JobPrinterConfig.job_id == Job.id, JobPrinterConfig.printer_id == printer_id),
            )
            # Jobs of a project only become claimable once the project is promoted to "queued".
            .outerjoin(Project, Project.id == Job.project_id)
            .where(Job.status.in_([JobStatus.QUEUED, JobStatus.BLOCKED]))
            .where(or_(Job.project_id.is_(None), Project.stage == "queued"))
            # A scheduled job that isn't due yet is skipped (not head-of-line): jobs behind it can still run.
            .where(or_(Job.not_before.is_(None), Job.not_before <= _now()))
            .order_by(Job.queue_position.asc())
        )
        # BIZ-365: a waived printer skips jobs carrying a part it keeps failing; at its stop threshold, or while a test print
        # is pending, it claims nothing but that test print.
        if printer.test_print_job_id is not None:
            await part_waivers.end_stale_test_print(session, printer)
            await session.commit()
        ctx = await dispatch_rules.claim_context(session, printer)    # BIZ-411: the rules the explainer shows, too
        conflicts, waived, only_job = ctx.conflicts, ctx.waived, ctx.only_job
        if only_job is None and part_waivers.stopped(printer, len(waived), await part_waivers.fleet_limits(session)):
            return
        job: Job | None = None
        config: JobPrinterConfig | None = None
        fit = None
        # The inner join means every row has both; the trailing (None, None) is the sentinel that lets pools queued after the last job run.
        candidates: list[tuple[Job | None, JobPrinterConfig | None]] = [(j, c) for j, c in (await session.execute(stmt)).all()]
        candidates.append((None, None))
        # BIZ-362: pools take their place in the queue by position; a pool this printer can use packs its next plate (in the
        # background) and the printer waits for it; any pool problem is a skip, never a block.
        pools_left = [] if only_job is not None or slice_only else [     # an offline printer never reserves pool parts
            g for g in await pools.active_pools(session) if await pools.eligible_on(session, g, printer)]
        # BIZ-402: inside an active priority timeblock, long jobs are tried first (in queue order); the regular pass below then
        # walks everything else in queue order, pools included. Short jobs are deprioritized, never blocked.
        # Only a job claimable here at its own place is boosted: a blocked one, or one whose slice already failed on this printer,
        # stays where it is (head-of-line blocking then applies at its real queue position, not ahead of every short job).
        block = None if only_job is not None else (
            await timeblocks.current(session) if self._cycle_block is _UNSET else self._cycle_block)
        boosted = [(j, c) for j, c in candidates
                   if j is not None and c is not None and block is not None and j.status == JobStatus.QUEUED
                   and not c.slice_failed and await self._is_boosted(session, j, block)]
        boosted_ids = {j.id for j, _ in boosted}
        ordered = [(j, c, True) for j, c in boosted] + [(j, c, False) for j, c in candidates if j is None or j.id not in boosted_ids]
        for cand_job, cand_config, is_boosted in ordered:
            while not is_boosted and pools_left and (cand_job is None or pools_left[0].queue_position <= cand_job.queue_position):  # pyright: ignore[reportOperatorIssue] -- queue_position is nullable only for rows outside the queue; every queued job and active pool has one
                if await self._pool_turn(session, pools_left.pop(0), printer, conflicts):
                    return
            if cand_job is None or cand_config is None:
                break
            # Every rule lives in dispatch_rules.job_exclusion (BIZ-411): test print only, bed, plan (BIZ-397), preference,
            # waiver, slice failed, filament, process profile. A failed slice blocks the job and STOPS here (head-of-line);
            # anything else skips to the next job (a filament mismatch or missing default process may suit another printer;
            # the unmatched sweep blocks it when no printer can, BIZ-358).
            exclusion = await dispatch_rules.job_exclusion(self, session, cand_job, cand_config, printer, ctx)
            if exclusion.blocks:
                await self._block_job(session, cand_job, exclusion.reason or "slicing failed")
                return
            if exclusion.eligible:
                job, config, fit = cand_job, cand_config, exclusion.fit
                break
        if job is None or config is None or fit is None:
            return
        job_id = job.id

        # A pre-sliced file only goes to a printer that prints that format as-is (create/PATCH and target sync already
        # refuse the rest; this catches configs that predate that check). Block, never fail — failed is terminal.
        source_file = await session.get(UploadedFile, job.uploaded_file_id)
        if source_file is not None and not model_targets.accepts_file(printer.printer_type, source_file.original_filename):
            await self._block_job(session, job, f"{printer.name} can't print this pre-sliced file as-is")
            return
        if source_file is not None and is_presliced_file(source_file):
            # Pre-sliced G-code carries its own machine eligibility (BIZ-263): a printer whose model it is not eligible for
            # (or whose model is unknown) must never get it, even if the config predates the rule. Block, never fail.
            verdict = await gcode_eligibility.evaluate(session, source_file, printer, confirmed=bool(job.eligibility_confirmed))
            if not verdict.allowed:
                await self._block_job(session, job, verdict.message)
                return
            # A cached version was sliced for one make/model: a printer whose machine preset changed since (another
            # nozzle, say) must not print it.
            version = (await session.execute(
                select(SlicedVersion).where(SlicedVersion.file_id == source_file.id))).scalar_one_or_none()
            if version is not None:
                cached_profile = await slicer_profiles.resolve_for_printer(session, printer, version.provider_plugin_id or ...)
                if version.machine_preset != cached_profile.profile:
                    await self._block_job(session, job, f"{printer.name} is no longer a {version.machine_preset} — this "
                                                        "cached version was sliced for that")
                    return
                nozzle_problem = slice_cache.nozzle_compatibility_reason(version, printer)
                if nozzle_problem:
                    await self._block_job(session, job, nozzle_problem)
                    return

        # Pre-flight: resolve the slicing provider for THIS printer (its preferred `gcode.produce` plugin, else the capability
        # default) and make sure it is usable before claiming this job (BIZ-291). Block (not fail) so the job auto-retries when
        # the provider comes back. Pre-sliced gcode jobs never touch the slicer, so they don't need one.
        # With the provider down, a job that allows cached slices may still go to THIS printer when a usable cached version
        # matches this printer's slice of it (BIZ-201) — dispatch then prints that version and never slices. Only a provider that
        # is down qualifies; a missing, disabled or ineligible one is for the user to fix (never a silent fallback, BIZ-250).
        cache_only_version: int | None = None
        provider_id: str | None = None
        if not is_presliced_file(source_file):
            resolution = await slicer_profiles.resolve_for_printer(
                session, printer, source_filename=source_file.original_filename if source_file else None)
            decision = await resolve_slicing(PrinterView.of(printer, resolution), source_file.original_filename if source_file else "")
            provider_id = decision.provider_id
            if decision.blocked:
                if decision.recoverable and job.allow_cached_slice and source_file is not None:
                    cache_only_version = await self._cached_version_for_claim(
                        session, job, config, printer, source_file, provider_id, fit.plan)
                if cache_only_version is None:
                    await self._block_job(session, job, decision.message or "slicing paused")
                    return

        # Claim → slice. Conditional UPDATE guards against a status change (e.g. a
        # user cancel) that committed while we awaited the Laminus health probe above.
        plate_number = job.plate_number
        # The slots this print uses (slicing and deduction follow it), with what each holds now: dispatch re-checks that.
        config.topology_revision = printer.topology_revision
        config.slot_plan = filament_matching.plan_to_json(filament_matching.pin_identities(fit.plan, printer.loaded_filaments))
        result = cast("CursorResult[Any]", await session.execute(
            update(Job)
            .where(Job.id == job_id, Job.status.in_([JobStatus.QUEUED, JobStatus.BLOCKED]))
            .values(status=JobStatus.SLICING, assigned_printer_id=printer_id, block_reason=None, unmatched_filaments=None, updated_at=_now())
        ))
        if result.rowcount == 0:
            return  # no longer claimable — bail without starting the slice/print
        self.start_sent.discard(job_id)
        await session.commit()

        self._spawn(
            self._run_slice_and_print(job_id, printer_id, plate_number, slice_only=slice_only,
                                      cache_only_version=cache_only_version, provider_id=provider_id),
            name=f"slice-{job_id}-{printer_id}",
        )
        await self._broadcast_job(job_id)

    async def _pool_turn(self, session: AsyncSession, group: ProjectGroup, printer: Printer, conflicts: AbstractSet[int]) -> bool:
        """Start packing `printer`'s next plate from pool `group`, unless it is busy, backing off, has nothing this printer can
        take, or already found nothing fits this printer's bed for the same parts. True = started (the claim stops here)."""
        gid = group.id
        if await preference.defer_pool(self,session,group,printer):
            return False
        if gid in self._pool_busy or self._pool_backoff.get(gid, 0) > _monotonic():
            return False
        take = await pools.takeable(session, group, printer, conflicts)
        skip = self._pool_skip(gid, printer.id)
        take = {k: v for k, v in take.items() if k not in skip}
        snapshot = tuple(sorted(take.items()))
        if not take or self._pool_nofit.get((gid, printer.id)) == snapshot:
            return False
        from .providers import construction
        constructor = construction.get_project_constructor()
        if constructor is None:
            return False
        self._pool_busy[gid] = printer.id
        task = asyncio.create_task(self._pack_pool_plate(gid, printer.id, constructor, snapshot, skip), name=f"pool-{gid}-{printer.id}")
        self._pool_tasks.add(task)
        task.add_done_callback(self._pool_tasks.discard)
        return True

    def _pool_skip(self, gid: int, printer_id: PrinterId) -> frozenset[int]:
        """Item ids of pool `gid` that `printer_id` must not be packed again for now (a plate of them was just dropped there)."""
        items, until = self._pool_dropped.get((gid, printer_id), (frozenset(), 0.0))
        if until <= _monotonic():
            self._pool_dropped.pop((gid, printer_id), None)
            return frozenset()
        return items

    async def _pool_plate_dropped(self, job_id: JobId, printer_id: PrinterId | None = None) -> None:
        """A pool plate was cancelled before it printed (slicing failed, it was blocked, the upload or start failed). Its parts
        are back in the pool; without this the same printer would pack, slice and drop the same plate again every cycle — a new
        file, a cancelled job and a notification each time. The parts are kept from THAT printer for `POOL_RETRY_DROPPED_S`
        (other printers, and this printer's other parts, carry on); after it, or a restart, they are tried again."""
        try:
            async with self._factory() as session:
                job = await session.get(Job, job_id)
                if job is None or job.pool_group_id is None:
                    return
                if printer_id is None:
                    printer_id = (await session.execute(select(JobPrinterConfig.printer_id).where(
                        JobPrinterConfig.job_id == job_id).limit(1))).scalar()
                if printer_id is None:
                    return
                items = frozenset(int(k) for k, n in json.loads(job.project_item_quantities or "{}").items() if int(n) > 0)
                key = (job.pool_group_id, printer_id)
            self._pool_dropped[key] = (self._pool_skip(*key) | items, _monotonic() + POOL_RETRY_DROPPED_S)
        except Exception:                              # noqa: BLE001 - bookkeeping never breaks the caller's failure handling
            logger.warning("pool plate %s: could not note the drop", job_id, exc_info=True)

    async def _pack_pool_plate(self, gid: GroupId, printer_id: PrinterId, constructor: ProjectConstructor, snapshot: tuple, skip: frozenset = frozenset()) -> None:
        job_id = None
        try:
            job_id = await pools.pack_plate(self._factory, gid, printer_id, constructor, skip_items=skip)
        except NothingFits:
            self._pool_nofit[(gid, printer_id)] = snapshot   # the printer claims the next job now
        except Exception:                              # noqa: BLE001 - a pack problem is a skip with a backoff, never a failure
            logger.warning("pool %s: packing a plate for printer %s failed; retrying in %ss", gid, printer_id,
                           POOL_BACKOFF_S, exc_info=True)
            self._pool_backoff[gid] = _monotonic() + POOL_BACKOFF_S
        else:
            self._pool_backoff.pop(gid, None)
        finally:
            self._pool_busy.pop(gid, None)
        self.wake()
        if job_id is not None:
            try:
                await self._broadcast_job(job_id)
            except Exception:                          # noqa: BLE001 - a broadcast never fails the pack
                logger.warning("pool %s: broadcasting job %s failed", gid, job_id, exc_info=True)

    async def settle_pool_packs(self) -> None:
        """Wait for the in-flight pool packs (tests, shutdown)."""
        while self._pool_tasks:
            await asyncio.gather(*list(self._pool_tasks), return_exceptions=True)


    async def _block_job(self, session: AsyncSession, job: Job, reason: str, *, notify: bool = False, unmatched_filaments: dict | None = None) -> None:
        job_id = job.id
        already = job.status == JobStatus.BLOCKED and job.block_reason == reason
        # Conditional UPDATE, mirroring the claim guard above: some call sites reach
        # here after an await (the Laminus health probe), so a concurrent status
        # change (e.g. a user cancel) may have committed in the gap. Only overwrite
        # if the job is still in a blockable state.
        result = cast("CursorResult[Any]", await session.execute(
            update(Job)
            .where(Job.id == job_id, Job.status.in_([JobStatus.QUEUED, JobStatus.BLOCKED]))
            # BIZ-362: a pool plate is bound to one printer; it is cancelled instead, so its parts go back into the pool.
            .values(status=JobStatus.CANCELLED if job.pool_group_id is not None else JobStatus.BLOCKED, block_reason=reason,
                    unmatched_filaments=unmatched_filaments, assigned_printer_id=None, updated_at=_now())
        ))
        if result.rowcount == 0:
            return  # no longer blockable — don't resurrect a cancelled job
        await session.commit()
        if job.pool_group_id is not None:
            await self._pool_plate_dropped(job_id)
        if not already:  # avoid broadcast spam when re-blocking with the same reason
            await self._broadcast_job(job_id)
            await self._publish_job_event("job.blocked", job_id, None, "core", {"reason": reason, "phase": "queue"},
                                          dedup=f"job.blocked:{job_id}:{_now()}")
            if notify:                                      # a block that needs the user (fleet-wide mismatch) is also announced
                await self._fire_webhooks(job_id, "job.blocked")
                await self._fire_notifications(job_id, "job.blocked", reason=reason, origin="core")


queue_engine = QueueEngine.__new__(QueueEngine)  # uninitialized singleton — init in lifespan
