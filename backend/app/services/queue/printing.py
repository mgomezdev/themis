"""From sliced to done: upload and start, the plate-clear gate, and the started / completed / failed / blocked transitions printers report.

Methods of `QueueEngine` (app/services/queue_engine.py), which inherits this mixin: `self` is the engine. Names that
module defines, and the collaborators tests replace there, are read as `_qe.<name>` at call time. See README.md here.
"""
# intra-package: the mixins read queue_engine's underscore names as `_qe._x` (tests patch them by name), so they are not renamed.
# pyright: reportPrivateUsage=false
from __future__ import annotations
import asyncio
import os
from pathlib import Path
from typing import Any, Mapping, cast
from sqlalchemy import and_, delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession
from ...models import (
    JobDetail,
    GcodeFile,
    Job,
    JobPrinterConfig,
    Printer,
    QueueConfig,
)
from ..local_files import remove_files
from .. import completion_events, job_details, print_record, print_snapshot, print_start, schedules
from ...eventing.hub import hub as event_hub
from .. import filament_matching, power_budget, printer_holds

import app.services.queue_engine as _qe
from ._engine_api import EngineContract
from ...enums import JobStatus, PrinterState
from ...database import rows_affected
from ...ids import JobId, PrinterId
from ..abstract_printer_client import AbstractPrinterClient, StartPrintOptions


class PrintingMixin(EngineContract):
    async def _reconcile_printing_jobs(self) -> None:
        """Reconcile jobs stuck in 'printing' against live printer state.

        Runs every queue cycle to catch missed _on_print_complete callbacks —
        not just on restart but also after MQTT reconnects or network blips.

        Decision matrix (printer must be connected + idle to act):
        - Printer not connected or not idle → skip (still in progress, paused, or offline)
        - Printer idle + normalized state FAILED → physical cancel on printer → job 'failed'
        - Printer idle + any other state → print completed → job 'complete'

        Bambu note: physical cancel goes to IDLE (no distinct cancelled state in the
        firmware), so it's indistinguishable from a successful finish here. The
        awaiting_plate_clear gate still holds the printer until the user clears the plate.
        """
        async with self._factory() as session:
            result = await session.execute(select(Job).where(Job.status == JobStatus.PRINTING))
            jobs_to_check = [
                (job.id, job.assigned_printer_id)
                for job in result.scalars().all()
            ]

        for job_id, printer_id in jobs_to_check:
            if printer_id is None:
                continue
            client = self._mgr._clients.get(printer_id)
            if client is not None:
                await self._track_print(job_id, client)     # before the completion below reads what the printer measured
            if client is None or not client.connected or not client.is_idle:
                continue  # still printing, paused, or offline — leave it alone

            # Printer is connected and idle: the print has ended one way or another.
            # Use the normalized state to distinguish a clean idle from a cancel/failure.
            ended_in_failure = False
            try:
                normalized = self._mgr.get_normalized_state(printer_id)
                ended_in_failure = normalized.get("state") == PrinterState.FAILED
            except Exception:
                _qe.logger.exception("Reconcile: could not get state for printer %s", printer_id)
                continue

            if ended_in_failure:
                # Elegoo/Snapmaker physical cancel: normalized state is FAILED.
                # Mark the job failed so the user can adjust settings before re-queueing.
                async with self._factory() as session:
                    origin = await self._origin_of(session, printer_id)
                await self.fail_started_job(job_id, printer_id, origin=origin,
                                            reason="print cancelled or ended with failure on the printer")
            else:
                # Normal completion (or Bambu cancel, which is indistinguishable from
                # a successful finish at the firmware level). Delegate to the same
                # handle_print_complete path used by the normal callback so gcode cleanup
                # and broadcasting are consistent.
                _qe.logger.info(
                    "Reconcile: job %s → complete (printer %s idle)", job_id, printer_id,
                )
                await self.handle_print_complete(printer_id)

    async def _track_print(self, job_id: JobId, client: AbstractPrinterClient) -> None:
        """Keeps a running print measurable across a restart: saves the client's tracking on the job, and hands the saved one
        to a client that has none. Never lets a failure stop the reconcile."""
        try:
            current = client.print_tracking()
            async with self._factory() as session:
                detail = await job_details.get_details_in(session, job_id, ["print_tracking"], origin="core")
                saved: dict[str, Any] | None = detail["print_tracking"]["value"]
                if current is None:
                    if saved:
                        client.resume_print_tracking(saved)
                elif isinstance(cast(object, current), dict) and current != saved:     # a stand-in client may answer anything
                    await job_details.set_details(session, job_id, job_details.CORE_ORIGIN, {"print_tracking": current})
                    await session.commit()
        except Exception:
            _qe.logger.exception("Print tracking failed for job %s", job_id)

    async def _has_pending_sliced_job(self, session: AsyncSession, printer_id: PrinterId) -> bool:
        stmt = (
            select(Job.id)
            .join(GcodeFile, and_(GcodeFile.job_id == Job.id, GcodeFile.printer_id == printer_id))
            .where(Job.status == JobStatus.SLICED, Job.warning_held.is_(False))
            .limit(1)
        )
        return (await session.execute(stmt)).first() is not None

    async def _try_resume_sliced_job(self, session: AsyncSession, printer_id: PrinterId) -> bool:
        """Pick up a pre-sliced job (gcode exists) and proceed to upload+print."""
        stmt = (
            select(Job, GcodeFile)
            .join(GcodeFile, and_(GcodeFile.job_id == Job.id, GcodeFile.printer_id == printer_id))
            .where(Job.status == JobStatus.SLICED, Job.warning_held.is_(False))
            .order_by(Job.queue_position.asc())
            .limit(1)
        )
        row = (await session.execute(stmt)).first()
        if row is None:
            return False

        job, gcode = row
        if not os.path.exists(gcode.path):
            _qe.logger.warning("Sliced gcode missing for job %s (printer %s); re-queuing", job.id, printer_id)
            await session.delete(gcode)
            job.status = JobStatus.QUEUED
            job.assigned_printer_id = None
            job.updated_at = _qe._now()
            await session.commit()
            await self._broadcast_job(job.id)
            return False

        config_result = await session.execute(
            select(JobPrinterConfig).where(
                JobPrinterConfig.job_id == job.id,
                JobPrinterConfig.printer_id == printer_id,
            )
        )
        config = config_result.scalar_one_or_none()
        printer = await session.get(Printer, printer_id)
        if printer is not None:
            bed_reason = await _qe.bed_requirement.reason(session, job.min_bed_mm, printer)
            if bed_reason:
                await self._block_job(session, job, bed_reason)
                return False
        loaded = (printer.loaded_filaments if printer else None) or []
        try:
            filament_selection = _qe._filament_selection(filament_matching.plan_for(config, loaded), loaded)
        except ValueError as exc:
            await self._handle_slice_failure(job.id, printer_id, str(exc))
            return False
        gcode_path = gcode.path
        plate_number = job.plate_number

        # Conditional UPDATE guards against a status change (e.g. a user cancel) that
        # committed during the DB round-trips above (config/printer lookups).
        result = cast("CursorResult[Any]", await session.execute(
            update(Job)
            .where(Job.id == job.id, Job.status == JobStatus.SLICED)
            .values(status=JobStatus.UPLOADING, assigned_printer_id=printer_id, printed_on_printer_id=printer_id,
                    updated_at=_qe._now())
        ))
        if result.rowcount == 0:
            return False  # no longer claimable
        self.start_sent.discard(job.id)
        await session.commit()
        self._spawn(
            self._do_upload_and_print(job.id, printer_id, gcode_path, plate_number, filament_selection),
            name=f"upload-{job.id}-{printer_id}",
        )
        await self._broadcast_job(job.id)
        return True

    async def _do_upload_and_print(
        self, job_id: JobId, printer_id: PrinterId, gcode_path: str, plate_number: int, filament_selection: dict[str, Any] | None
    ) -> None:
        """Serialize refresh and dispatch; reject a preparation against an obsolete topology."""
        from ..printer_topology import lock_for, check_assignment
        async with lock_for(printer_id):
            try:
                async with self._factory() as session:
                    printer = await check_assignment(session, job_id, printer_id)
                    client = self._mgr.get_client(printer_id)
                    if (not printer.queue_on or printer.awaiting_plate_clear or not client.is_idle
                            or self._mgr.is_awaiting_plate_clear(printer_id)
                            or await printer_holds.reasons(session, [printer])):     # BIZ-413/414: held since the claim
                        await self._park_upload(session, job_id, printer_id)
                        return
                    # BIZ-412: take a heating slot before the upload; none free = wait as `sliced` for one
                    peers = {p.id: p for p in (await session.execute(select(Printer))).scalars()}
                    if not power_budget.try_reserve(printer_id, peers, await power_budget.budget(session)):
                        power_budget.mark_waiting(job_id)
                        await self._park_upload(session, job_id, printer_id)
                        return
                try:
                    await self._upload_and_start_current(job_id, printer_id, gcode_path, plate_number, filament_selection)
                finally:
                    power_budget.release_unsent(printer_id)
            except ValueError as exc:
                async with self._factory() as session:
                    current = await session.get(Job, job_id)
                    still_assigned = current is not None and current.status == JobStatus.UPLOADING and current.assigned_printer_id == printer_id
                if still_assigned:
                    await self._handle_slice_failure(job_id, printer_id, str(exc))

    async def _upload_and_start_current(self, job_id: JobId, printer_id: PrinterId, gcode_path: str, plate_number: int,
                                        filament_selection: dict[str, Any] | None) -> None:
        loop = asyncio.get_running_loop()
        client = self._mgr.get_client(printer_id)
        gcode_filename = os.path.basename(gcode_path)

        if client.file_upload_supported:
            upload_error_msg = None
            try:
                data = await asyncio.to_thread(Path(gcode_path).read_bytes)
                upload_ok = await loop.run_in_executor(
                    self._executor, client.upload_file, data, gcode_filename
                )
            except Exception as e:
                _qe.logger.exception("Gcode upload failed for job %s on printer %s", job_id, printer_id)
                upload_ok = False
                upload_error_msg = f"Gcode upload failed: {e}"
            if not upload_ok:
                _qe.logger.warning("Upload of %s to printer %s reported failure for job %s",
                               gcode_filename, printer_id, job_id)
                reason = upload_error_msg or "Gcode upload reported failure by printer"
                await self._fail_job_post_slice(job_id, printer_id, reason)
                return

        from ..abstract_printer_client import StartPrintOptions
        opts = StartPrintOptions(
            plate_id=plate_number,
            gcode_path=gcode_filename,
            slot_plan=(filament_selection or {}).get('slot_plan'),
            loaded_filaments=(filament_selection or {}).get('loaded_filaments'),
        )
        async with print_start.lock_for(printer_id):
            from ..printer_topology import check_assignment
            async with self._factory() as session:
                await check_assignment(session, job_id, printer_id)
                if self._mgr.get_client(printer_id) is not client or not client.connected:
                    raise ValueError("Printer session changed or disconnected during upload")
                reserved = client.is_idle and await print_start.reserve_plate(session, self._mgr, printer_id, queued=True)
                if not reserved:
                    await self._park_upload(session, job_id, printer_id)
                    return
            self.start_sent.add(job_id)
            start_error_msg = await self._send_start(client, printer_id, job_id, gcode_filename, opts)
            if not start_error_msg:
                power_budget.started(printer_id)
                async with self._factory() as session:
                    origin = await self._origin_of(session, printer_id)
                if not await self.mark_printing(job_id, printer_id, origin=origin):
                    return
        if start_error_msg:
            await self._fail_job_post_slice(job_id, printer_id, start_error_msg)
        else:
            await self._broadcast_job(job_id)

    async def _park_upload(self, session: AsyncSession, job_id: JobId, printer_id: PrinterId) -> None:
        await session.execute(update(Job).where(Job.id == job_id, Job.status == JobStatus.UPLOADING, Job.assigned_printer_id == printer_id)
                              .values(status=JobStatus.SLICED, assigned_printer_id=None, updated_at=_qe._now()))
        await session.commit()
        await self._broadcast_job(job_id)
        self.wake()

    async def _send_start(self, client: AbstractPrinterClient, printer_id: PrinterId, job_id: JobId, filename: str,
                          options: StartPrintOptions | None) -> str | None:
        # A failed return or exception can mean a lost response. Keep the durable plate gate.
        start_error_msg = None
        try:
            start_ok = await print_start.send(client, filename, options, executor=self._executor)
        except Exception as e:
            _qe.logger.exception("start_print failed for job %s on printer %s", job_id, printer_id)
            start_ok = False
            start_error_msg = f"Start print failed: {e}"
        if not start_ok:
            _qe.logger.warning("start_print of %s on printer %s reported failure for job %s",
                           filename, printer_id, job_id)
            return start_error_msg or "Start print reported failure by printer"
        return None

    async def _origin_of(self, session: AsyncSession, printer_id: PrinterId | None) -> str | None:
        """The plugin that owns a printer: the `origin` of the events core publishes for what that printer's plugin reported."""
        printer = await session.get(Printer, printer_id) if printer_id is not None else None
        return printer.plugin_id if printer is not None else None

    async def _drop_gcode(self, session: AsyncSession, job_id: JobId, printer_id: PrinterId) -> list[str]:
        """Delete the job's G-code row in the caller's transaction; returns its file for `remove_files` after the commit."""
        gcode_result = await session.execute(select(GcodeFile).where(GcodeFile.job_id == job_id, GcodeFile.printer_id == printer_id))
        gcode = gcode_result.scalar_one_or_none()
        if gcode is None:
            return []
        await session.delete(gcode)
        return [gcode.path]

    async def _hold_plate_gate(self, session: AsyncSession, printer_id: PrinterId) -> Printer | None:
        """The printer must not auto-claim the next job onto an uncleared plate: set from the start of a print, and again at its end
        (a missed completion callback can never let it grab another job)."""
        self._mgr.set_awaiting_plate_clear(printer_id, True)
        printer = await session.get(Printer, printer_id)
        if printer is not None:
            printer.awaiting_plate_clear = True
        return printer

    async def mark_printing(self, job_id: JobId, printer_id: PrinterId, *, origin: str | None, details: Mapping[str, Any] | None = None,
                            only_from: tuple[str, ...] | None = None) -> bool:
        """The printer began a job's physical print: status `printing`, the plate gate, the print-start detail and the durable
        `job.started` event in ONE transaction. `only_from` makes it an atomic claim (a repeat or a job in another state is a no-op
        returning False); without it only a cancelled/complete job is refused (the queue's own start path)."""
        async with self._factory() as session:
            now = _qe._now()
            # One conditional write, first: a cancel landing around it is either seen here or applies after, never overwritten.
            allowed = Job.status.in_(only_from) if only_from is not None else Job.status.not_in((JobStatus.CANCELLED, JobStatus.COMPLETE))
            claim = await session.execute(update(Job).where(Job.id == job_id, allowed)
                                          .values(status=JobStatus.PRINTING, printed_on_printer_id=printer_id, updated_at=now))
            if rows_affected(claim) == 0:
                return False
            job = await session.get(Job, job_id)
            assert job is not None  # the claim above just matched this row
            # BIZ-404: keep the printed artifact's plate geometry on the job (the GcodeFile goes once the print ends); a new
            # attempt starts with no skipped objects and no closeout.
            gcode = (await session.execute(select(GcodeFile).where(GcodeFile.job_id == job_id, GcodeFile.printer_id == printer_id)
                                           .order_by(GcodeFile.id.desc()).limit(1))).scalar_one_or_none()
            job.plate_objects = gcode.plate_objects if gcode is not None else None
            job.skipped_objects = None
            job.plate_closeout = None
            job.printed_seconds = None
            printer = await self._hold_plate_gate(session, printer_id)
            await job_details.set_details(session, job_id, origin or "core", {"print_start_time": now, **(details or {})})
            # A new attempt must not resume the last one's tracking after a restart.
            await job_details.set_details(session, job_id, job_details.CORE_ORIGIN, {"print_tracking": None})
            # What it printed with (process profile, overrides, the filament in each used slot), for an exact reprint later.
            snapshot = await print_snapshot.capture(session, job, printer)
            if snapshot is not None:
                await job_details.set_details(session, job_id, job_details.CORE_ORIGIN, {print_snapshot.FIELD: snapshot})
            # Observers (inventory snapshots the spools in use) react to this durable event; the queue names none of them.
            await completion_events.enqueue_job_started(session, job, printer_id, origin=origin or "core",
                                                        loaded_filaments=(printer.loaded_filaments if printer else None))
            # BIZ-423: the frozen record of what was sent (file, slice, printer, slots); spool details follow from its subscriber.
            usage = (await job_details.get_details_in(session, job_id, ["filament_usage_context"], origin="core"))["filament_usage_context"]
            record = await print_record.capture(session, job, printer, sent_at=now, attempt_id=print_record.attempt_of(usage))
            if record is not None:
                job.print_record = record
            await session.commit()
        event_hub.wake()
        # Saved now too: a restart in the first minutes must still be able to take this print up.
        try:
            await self._track_print(job_id, self._mgr.get_client(printer_id))
        except (KeyError, ValueError):
            pass                                  # no client for it (dormant, removed): nothing to save
        return True

    async def handle_print_complete(self, printer_id: PrinterId, job_id: JobId | None = None) -> None:
        """Called by PrinterManager when the printer's vendor client signals print done: the printer's plugin reporting `complete`.
        `job_id`: the job that was printing when the signal came in; any other one is a newer print and stays as it is."""
        async with self._factory() as session:
            job = (await session.execute(select(Job).where(Job.status == JobStatus.PRINTING, Job.assigned_printer_id == printer_id))
                   ).scalar_one_or_none()
            if job is None or job_id not in (None, job.id):
                return
            job_id, origin = job.id, await self._origin_of(session, printer_id)
        await self.complete_job(job_id, printer_id, origin=origin)

    async def complete_job(self, job_id: JobId, printer_id: PrinterId, *, origin: str | None, details: Mapping[str, Any] | None = None) -> bool:
        """Finish a `printing` job: the status, gcode cleanup, plate gate, the reported details and the durable `job.complete` event
        in ONE transaction (so a forced failure leaves none of them). False when another completion path already won."""
        async with self._factory() as session:
            now = _qe._now()
            # Conditional UPDATE claims the completion atomically. The vendor client's completion callback and
            # _reconcile_printing_jobs can both observe status=="printing" for the same job (several awaits separate that read
            # from this commit); without the guard both would proceed and double the inventory deduction, lifetime counters, and
            # job.complete webhook. Only the caller that flips the row wins.
            claim = await session.execute(update(Job).where(Job.id == job_id, Job.status == JobStatus.PRINTING)
                                          .values(status=JobStatus.COMPLETE, completed_at=now, updated_at=now))
            if rows_affected(claim) == 0:
                return False
            # The wear counters, the spool deduction and the notices are effects of the durable `job.complete` event written below,
            # in THIS transaction (completion_events.py): they cannot be lost after the commit and cannot run twice. The printer's
            # loaded slots travel with it, because they may change once the print is over.
            job = await session.get(Job, job_id)
            assert job is not None  # the claim above just matched this row
            printer = await self._hold_plate_gate(session, printer_id)
            used_gcode = await self._drop_gcode(session, job_id, printer_id)
            reported: dict[str, Any] = {"print_end_time": now, "result": "success"}
            job.printed_seconds = completion_events.printed_seconds(printer_id)
            if job.best_seconds is not None:
                reported["print_seconds"] = job.best_seconds
            if job.actual_filament_grams is not None:
                reported["filament_usage"] = {"grams": job.actual_filament_grams, "breakdown": job.actual_filament_breakdown}
            await job_details.set_details(session, job_id, origin or "core", {**reported, **(details or {})})
            await session.execute(delete(JobDetail).where(JobDetail.job_id == job_id, JobDetail.field == "blocked_reason"))
            await completion_events.enqueue_job_complete(session, job, printer_id, source="queue", origin=origin or "core",
                                                         loaded_filaments=printer.loaded_filaments if printer else None)
            await session.commit()
        await remove_files(used_gcode)
        event_hub.wake()
        return True

    async def fail_started_job(self, job_id: JobId, printer_id: PrinterId, *, reason: str, origin: str | None,
                               details: Mapping[str, Any] | None = None, fire_notices: bool = False) -> bool:
        """A started print ended in failure: `failed` (terminal), the printer KEPT (after the start only a user releases it), no spool
        deduction, the failure details, and a best-effort `job.failed`. False when the job is not `printing` any more."""
        async with self._factory() as session:
            now = _qe._now()
            claim = await session.execute(update(Job).where(Job.id == job_id, Job.status == JobStatus.PRINTING)
                                          .values(status=JobStatus.FAILED, completed_at=now, updated_at=now, block_reason=reason,
                                                  deduction_skipped=True))
            if rows_affected(claim) == 0:
                return False
            used_gcode = await self._drop_gcode(session, job_id, printer_id)
            await job_details.set_details(session, job_id, origin or "core",
                                          {"print_end_time": now, "result": "failure", "failure_reason": reason, **(details or {})})
            await session.execute(delete(JobDetail).where(JobDetail.job_id == job_id, JobDetail.field == "blocked_reason"))
            printer = await session.get(Printer, printer_id)
            await completion_events.enqueue_attempt_ended(session, job_id, printer_id, result="failed", origin=origin or "core",
                                                          loaded_filaments=printer.loaded_filaments if printer else None)
            await session.commit()
        await remove_files(used_gcode)
        event_hub.wake()
        _qe.logger.warning("Job %s → failed on printer %s: %s", job_id, printer_id, reason)
        await self._pause_failing_printer(printer_id)
        await self._broadcast_job(job_id)
        await self._publish_job_event("job.failed", job_id, printer_id, origin, {"reason": reason, "phase": "print"}, dedup=f"job.failed:{job_id}:{now}")
        if fire_notices:
            await self._fire_webhooks(job_id, "job.failed")
            await self._fire_notifications(job_id, "job.failed", printer_id=printer_id, reason=reason, origin=origin)
        return True

    async def _pause_failing_printer(self, printer_id: PrinterId) -> bool:
        """After `queue_config.pause_after_failed_prints` failed prints in a row (0 = never) the printer's queue is switched off,
        with the reason on the printer and a notification: the brake for plates cleared without results, where no part is ever
        named. A good print in between starts the count again. Switching the queue back on resumes the printer but does not
        forget the run: one more failed print pauses it again, until a print succeeds. Never raises (it runs inside failure
        handling)."""
        try:
            async with print_start.lock_for(printer_id), self._factory() as session:
                cfg = await session.get(QueueConfig, 1)
                limit = int(cfg.pause_after_failed_prints) if cfg is not None and cfg.pause_after_failed_prints is not None else 3  # pyright: ignore[reportUnnecessaryComparison] -- defensive: a legacy row may hold NULL despite the non-null column type
                printer = await session.get(Printer, printer_id)
                # A queue its schedule switched off still counts (BIZ-403): the print ran under the schedule, and the safety
                # reason replaces "Off schedule" so the next start event leaves the printer off.
                if limit <= 0 or printer is None or (not printer.queue_on and not schedules.is_off_schedule(printer)):
                    return False
                # Only prints that STARTED count (they carry the print-start detail): an upload or start error is a failed job,
                # not a failed print.
                started = select(JobDetail.job_id).where(JobDetail.field == "print_start_time")
                last = (await session.execute(
                    select(Job.status).where(Job.printed_on_printer_id == printer_id, Job.status.in_([JobStatus.COMPLETE, JobStatus.FAILED]),
                                             Job.id.in_(started))
                    .order_by(Job.completed_at.desc(), Job.id.desc()).limit(limit))).scalars().all()
                if len(last) < limit or any(s != "failed" for s in last):
                    return False
                reason = f"{limit} prints failed in a row"
                printer.queue_on, printer.queue_paused_reason, name = False, reason, printer.name
                await session.commit()
            _qe.logger.warning("Printer %s paused: %s", printer_id, reason)
            await _qe.notify("printer.paused", None, f"{name} paused", f"{name}: {reason}. Its queue is off until you switch it "
                             "back on (Fleet).", message_id=f"printer.paused:{printer_id}:{_qe._now()}")
            return True
        except Exception:                              # noqa: BLE001
            _qe.logger.exception("Could not check printer %s for repeated failures", printer_id)
            return False

    async def note_print_blocked(self, job_id: JobId, printer_id: PrinterId, *, origin: str | None, reason: str,
                                 details: Mapping[str, Any] | None = None) -> bool:
        """A printer halted a started print (filament runout, a hardware fault, ...). A NOTICE ONLY: the job stays `printing` on its
        printer (`blocked` elsewhere means "released, re-evaluate": flipping it here would let another printer claim a job whose
        physical print is only paused). The reason is kept as the `blocked_reason` detail and published as best-effort `job.blocked`
        (`phase: "print"`); the same reason repeated while the job still prints is one notice. The print ends through `complete` /
        `failed`, which clear it. False for a job that is not `printing` or a repeated reason."""
        async with self._factory() as session:
            job = await session.get(Job, job_id)
            if job is None or job.status != JobStatus.PRINTING:
                return False
            who = origin or "core"
            known = (await session.execute(select(JobDetail).where(JobDetail.job_id == job_id, JobDetail.field == "blocked_reason",
                                                                  JobDetail.origin == who))).scalar_one_or_none()
            if known is not None and known.value == reason:
                return False
            await job_details.set_details(session, job_id, who, {"blocked_reason": reason, **(details or {})})
            await session.commit()
            # BIZ-414: with `hold_on_print_halt`, the printer takes no queue work after this print until a person resumes it.
            held_name: str | None = None
            cfg = await printer_holds.config(session)
            if cfg is not None and cfg.hold_on_print_halt \
                    and await printer_holds.place(session, printer_id, "halt", f"Print halted: {reason}"):
                await session.commit()
                printer = await session.get(Printer, printer_id)
                held_name = printer.name if printer is not None else f"printer {printer_id}"
        if held_name is not None:
            await printer_holds.announce(held_name, printer_id, f"Print halted: {reason}")
        await self._publish_job_event("job.blocked", job_id, printer_id, origin, {"reason": reason, "phase": "print"},
                                      dedup=f"job.blocked:{job_id}:print:{_qe._now()}")
        await self._fire_webhooks(job_id, "job.blocked")
        await self._fire_notifications(job_id, "job.blocked", printer_id=printer_id, reason=reason, origin=origin)
        return True
