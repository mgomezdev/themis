from __future__ import annotations
import asyncio
import logging
import time
from dataclasses import asdict
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

from .abstract_printer_client import AbstractPrinterClient
from .events import event_bus
from .inventory import refs as inventory_refs
from .printer_client_factory import create_client
from .printer_events import AlarmsReported, FilamentsChanged, PrinterStateChanged, PrintCompleted
from .printer_identity import dormant_reason
from ..enums import JobStatus
from ..ids import JobId, PrinterId

logger = logging.getLogger(__name__)


def _slots_signature(slots: list) -> list[dict]:
    """Slots without their unset (None) keys: a first report and the same report merged with the stored slot differ only by Themis-owned keys
    that are None, which is not a change in what is loaded."""
    return [{k: v for k, v in slot.items() if v is not None} for slot in slots]


class PrinterManager:
    def __init__(self) -> None:
        self._clients: dict[PrinterId, AbstractPrinterClient] = {}
        self._topology_invalid: set[PrinterId] = set()
        self._topology_validated: set[PrinterId] = set()
        self._awaiting_plate_clear: set[PrinterId] = set()
        self._on_state_broadcast: Callable | None = None
        self._on_job_complete: Callable | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._session_factory: async_sessionmaker | None = None
        self._subscribed = False
        self._printer_plugin: dict[PrinterId, str | None] = {}
        # Liveness: when each currently-offline printer was first seen offline, and the ones past the user's cutoff ("dead"). Held in
        # memory (a restart restarts the clock); sampled from `client.connected`, which is the authoritative connection state.
        self._clock: Callable[[], float] = time.monotonic
        self._offline_since: dict[PrinterId, float] = {}
        self._dead: set[PrinterId] = set()
        self._on_connectivity: Callable | None = None
        self._busy: set[PrinterId] = set()          # BIZ-414: printers last seen running something (for the "busy" edge)
        self._tracked: dict[PrinterId, tuple] = {}  # what of each client's print tracking was last announced
        # BIZ-369: printers whose setup no connection has confirmed yet (`printers.configured` False); never ready for work.
        self._unconfigured: set[PrinterId] = set()

    def subscribe_events(self) -> None:
        """Route the bus's printer events to the handlers that act on them. Idempotent: the bus is process-wide and the app
        lifespan runs once per client in tests."""
        if self._subscribed:
            return
        self._subscribed = True
        event_bus.subscribe(PrinterStateChanged, lambda e: self.on_state_change(e.printer_id, e.state))
        # completing a job (DB commit, inventory deduction, webhooks) must never be cut short by the bus's handler timeout
        event_bus.subscribe(PrintCompleted, lambda e: self.on_print_complete(e.printer_id, e.state), timeout=None)
        event_bus.subscribe(FilamentsChanged, lambda e: self.on_filament_change(e.printer_id, e.slots))
        event_bus.subscribe(AlarmsReported, lambda e: self.on_alarms(e.printer_id, e.alarms))

    def set_broadcast_callback(self, cb: Callable) -> None:
        self._on_state_broadcast = cb

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def set_session_factory(self, factory: async_sessionmaker) -> None:
        self._session_factory = factory

    def set_job_complete_callback(self, cb: Callable) -> None:
        self._on_job_complete = cb

    async def load_awaiting_plate_clear_from_db(self) -> None:
        if not self._session_factory:
            return
        async with self._session_factory() as session:
            from ..models import Printer
            result = await session.execute(
                select(Printer.id).where(Printer.awaiting_plate_clear == True)  # noqa: E712
            )
            ids = {row[0] for row in result.all()}
            self.load_awaiting_plate_clear(ids)

    async def load_configured_from_db(self) -> None:
        if not self._session_factory:
            return
        async with self._session_factory() as session:
            from ..models import Printer
            result = await session.execute(select(Printer.id).where(Printer.configured == False))  # noqa: E712
            self._unconfigured = {row[0] for row in result.all()}
            from ..plugins.printer_topology import PrinterTopology
            self._topology_validated.clear()
            for row in (await session.execute(select(Printer).where(Printer.topology.is_not(None)))).scalars():
                try:
                    PrinterTopology.model_validate(row.topology)
                except ValueError:
                    continue
                self._topology_validated.add(row.id)
            self._topology_invalid = set((await session.execute(select(Printer.id).where(Printer.topology_error.is_not(None)))).scalars())

    def set_configured(self, printer_id: PrinterId, configured: bool) -> None:
        if configured:
            self._unconfigured.discard(printer_id)
        else:
            self._unconfigured.add(printer_id)

    def is_configured(self, printer_id: PrinterId) -> bool:
        return printer_id not in self._unconfigured

    async def mark_configured(self, printer_id: PrinterId, session_factory: async_sessionmaker[AsyncSession] | None = None, *, broadcast: bool = True,
                              still_current: Callable[[object], bool] | None = None) -> bool:
        """A connection succeeded: persist `configured`, clear the last error, and tell the UI. `still_current(printer)` is
        checked against the committed row under the write lock; when it says the success is stale, nothing changes (False)."""
        factory = session_factory or self._session_factory
        if still_current is not None and factory:
            from . import printer_setup
            if not await printer_setup.write_if_current(factory, printer_id, still_current, True, None):
                return False
            factory = None                                   # already persisted (and set in memory) under the lock
        else:
            self.set_configured(printer_id, True)
        if factory:
            async with factory() as session:
                from ..models import Printer
                printer = await session.get(Printer, printer_id)
                if printer is not None:
                    printer.configured, printer.config_error = True, None
                    await session.commit()
        factory = session_factory or self._session_factory
        client = self._clients.get(printer_id)
        # The success is recorded: a follow-up step failing must not be mistaken for a failed connection test (GH #260).
        if isinstance(client, AbstractPrinterClient) and factory:
            try:
                await self.on_topology_change(printer_id)
            except Exception:
                logger.exception("Topology refresh after configuring printer %s failed", printer_id)
        if self._on_connectivity is not None:
            try:
                await self._on_connectivity(printer_id, "configured", False)   # it may claim now: don't wait for the next tick
            except Exception:
                logger.exception("Connectivity handler failed for printer %s", printer_id)
        if broadcast and self._on_state_broadcast:
            try:
                await self._on_state_broadcast("printer_configured",
                                               {"printer_id": printer_id, "configured": True, "config_error": None})
            except Exception:
                logger.exception("Broadcasting that printer %s is configured failed", printer_id)
        return True

    async def connect_all_enabled_printers(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        if not session_factory:
            return
        from . import printer_setup, printer_ownership
        async with session_factory() as session:
            from ..models import Printer
            result = await session.execute(
                select(Printer).where(Printer.enabled == True)  # noqa: E712
            )
            printers = result.scalars().all()
            incomplete: set[int] = set()
            for printer in printers:                  # no client (no login attempt) for a printer missing a required field
                owner = await printer_ownership.conflict(session, printer.connection_config, printer.id)
                if owner is not None:
                    printer.configured, printer.config_error = False, printer_ownership.reason(owner)
                    self.set_configured(printer.id, False)
                    incomplete.add(printer.id)
                    continue
                missing = printer_setup.missing_required(printer_setup.fields_for(printer), printer.connection_config or {})
                if missing:
                    printer.configured, printer.config_error = False, printer_setup.missing_reason(missing)
                    self.set_configured(printer.id, False)
                    incomplete.add(printer.id)
            if incomplete:
                await session.commit()
        for printer in printers:
            self.set_printer_plugin(printer.id, printer.plugin_id)
            if printer.id in incomplete:
                logger.warning("Not connecting printer %s (id=%s): %s", printer.name, printer.id, printer.config_error)
                continue
            try:
                client = create_client(printer)
                self.connect_printer(printer.id, client)
            except Exception:
                logger.exception("Failed to connect printer %s (id=%s)", printer.name, printer.id)

    def register_client(self, printer_id: PrinterId, client: AbstractPrinterClient) -> None:
        self._clients[printer_id] = client
        self._offline_since.pop(printer_id, None)
        self._dead.discard(printer_id)
        self.sample_connectivity(printer_id)            # a printer that is not up at registration starts its offline clock now

    # --- liveness: online / undead (offline, under the cutoff) / dead (offline for the cutoff or longer) ---------------

    def set_connectivity_callback(self, cb: Callable | None) -> None:
        """`async cb(printer_id, edge, was_dead)` for each offline->online edge seen on telemetry, so the queue can react promptly."""
        self._on_connectivity = cb

    def sample_connectivity(self, printer_id: PrinterId) -> tuple[str | None, bool]:
        """Compare `client.connected` with what was last seen: `("offline", False)` on the first sight of an outage, `("online", was_dead)`
        when a printer that was offline is back, else `(None, False)`. No other effects."""
        client = self._clients.get(printer_id)
        if client is None:
            self._offline_since.pop(printer_id, None)
            self._dead.discard(printer_id)
            return None, False
        if getattr(client, "connected", True):          # a client without the property is treated as up
            if printer_id in self._offline_since:
                del self._offline_since[printer_id]
                was_dead = printer_id in self._dead
                self._dead.discard(printer_id)
                return "online", was_dead
            return None, False
        if printer_id not in self._offline_since:
            self._offline_since[printer_id] = self._clock()
            return "offline", False
        return None, False

    def sample_all(self) -> list[tuple[PrinterId, str, bool]]:
        """`sample_connectivity` for every printer; only the ones that changed: `(printer_id, edge, was_dead)`."""
        out: list[tuple[PrinterId, str, bool]] = []
        for pid in list(self._clients):
            edge, was_dead = self.sample_connectivity(pid)
            if edge is not None:
                out.append((pid, edge, was_dead))
        return out

    def offline_seconds(self, printer_id: PrinterId) -> float | None:
        since = self._offline_since.get(printer_id)
        return None if since is None else max(0.0, self._clock() - since)

    def liveness(self, printer_id: PrinterId, cutoff_minutes: int) -> str | None:
        """`online`, `undead` (offline but under the cutoff: still part of queue processing), `dead` (offline for the cutoff or longer;
        never when the cutoff is 0), or None for a printer Themis has no client for."""
        if printer_id not in self._clients:
            return None
        offline = self.offline_seconds(printer_id)
        if offline is None:
            return "online"
        return "dead" if cutoff_minutes > 0 and offline >= cutoff_minutes * 60 else "undead"

    def newly_dead(self, cutoff_minutes: int) -> list[PrinterId]:
        """Printers that crossed the cutoff since the last call (each is reported once per outage); with cutoff 0 nobody is dead."""
        if cutoff_minutes <= 0:
            self._dead.clear()
            return []
        fresh = [pid for pid in list(self._offline_since) if pid not in self._dead and self.liveness(pid, cutoff_minutes) == "dead"]
        self._dead.update(fresh)
        return fresh

    def is_dead(self, printer_id: PrinterId) -> bool:
        return printer_id in self._dead

    def seconds_until_next_dead(self, cutoff_minutes: int) -> float | None:
        """Seconds until the next offline printer crosses the cutoff (None when none will), floored at 1 s."""
        if cutoff_minutes <= 0:
            return None
        waits = [cutoff_minutes * 60 - (self.offline_seconds(pid) or 0.0) for pid in self._offline_since if pid not in self._dead]
        return max(1.0, min(waits)) if waits else None

    def get_client(self, printer_id: PrinterId) -> AbstractPrinterClient:
        reason = dormant_reason(self._printer_plugin.get(printer_id))
        if reason is not None:
            raise ValueError(reason)
        return self._clients[printer_id]

    def get_all_printer_ids(self) -> list[PrinterId]:
        return list(self._clients.keys())

    def is_awaiting_plate_clear(self, printer_id: PrinterId) -> bool:
        return printer_id in self._awaiting_plate_clear

    def set_printer_plugin(self, printer_id: PrinterId, plugin_id: str | None) -> None:
        """Remember which plugin serves a printer, so a disabled or removed plugin makes its printers dormant (not ready)."""
        self._printer_plugin[printer_id] = plugin_id

    def forget_printer(self, printer_id: PrinterId) -> None:
        """Drop a deleted printer's plugin mapping (ids can be reused, and a stale mapping would make the new printer dormant)."""
        self._printer_plugin.pop(printer_id, None)
        self._topology_invalid.discard(printer_id)
        self._topology_validated.discard(printer_id)

    def is_printer_ready(self, printer_id: PrinterId) -> bool:
        client = self._clients.get(printer_id)
        if client is None:
            return False
        if dormant_reason(self._printer_plugin.get(printer_id)) is not None:
            return False
        if printer_id not in self._topology_validated or printer_id in self._topology_invalid or printer_id in self._unconfigured:
            return False
        return client.connected and client.is_idle and printer_id not in self._awaiting_plate_clear

    def set_awaiting_plate_clear(self, printer_id: PrinterId, awaiting: bool) -> None:
        if awaiting:
            self._awaiting_plate_clear.add(printer_id)
        else:
            self._awaiting_plate_clear.discard(printer_id)

    def load_awaiting_plate_clear(self, printer_ids: set[PrinterId]) -> None:
        self._awaiting_plate_clear = printer_ids.copy()

    def get_normalized_state(self, printer_id: PrinterId) -> dict[str, Any]:
        client = self._clients[printer_id]
        state = client.serialize_state(printer_id)
        # Override connected with the client-level property (authoritative source)
        state["connected"] = client.connected
        state["capabilities"] = asdict(client.get_capabilities())
        state["awaiting_plate_clear"] = self.is_awaiting_plate_clear(printer_id)
        # The client's own verdict (e.g. Bambu FINISH mid-calibration is busy, Moonraker FAILED is idle), so the UI never
        # rebuilds "may the plate be cleared" from `state`; plate-cleared refuses a connected printer whose client is not idle.
        state["idle"] = bool(client.connected) and bool(getattr(client, "is_idle", False))   # unknown = not idle
        # Always present, so a resumed printer's frame clears the reason the UI is showing.
        from .alarms import status_reason
        try:
            state["status_reason"] = status_reason(state.get("state"), client.get_alarms())
        except Exception:
            logger.exception("Reading alarms failed for printer %s", printer_id)
            state["status_reason"] = None
        return state

    async def on_state_change(self, printer_id: PrinterId, vendor_state: object) -> None:
        edge, was_dead = self.sample_connectivity(printer_id)
        if edge == "online" and self._on_connectivity is not None:
            try:
                await self._on_connectivity(printer_id, edge, was_dead)
            except Exception:
                logger.exception("Connectivity handler failed for printer %s", printer_id)
        client = self._clients.get(printer_id)
        if client is not None:
            busy = bool(getattr(client, "connected", False)) and not client.is_idle
            if busy and printer_id not in self._busy and self._on_connectivity is not None:
                self._busy.add(printer_id)
                try:
                    await self._on_connectivity(printer_id, "busy", False)   # BIZ-414: was that print sent by Themis?
                except Exception:
                    logger.exception("Connectivity handler failed for printer %s", printer_id)
            elif not busy:
                self._busy.discard(printer_id)
        if client is not None and self._on_connectivity is not None:
            try:
                tracking = client.print_tracking()
                key = (tracking.get("file"), tracking.get("seen"), tracking.get("warmup_s")) if isinstance(tracking, dict) else None
                if key is not None and key != self._tracked.get(printer_id):
                    self._tracked[printer_id] = key
                    await self._on_connectivity(printer_id, "tracking", False)    # save it: a restart would need it
            except Exception:
                logger.exception("Saving print tracking failed for printer %s", printer_id)
        from . import printer_setup
        # The first live connection confirms setup — but not while a test is pending or running: after a connection change the
        # old client may still report until the test replaces it, and that must not vouch for the new, untested config.
        if client is not None and printer_id in self._unconfigured and getattr(client, "connected", False) \
                and not printer_setup.is_pending(printer_id):
            try:
                await self.mark_configured(printer_id)            # the first live connection confirms the setup (BIZ-369)
            except Exception:
                logger.exception("Marking printer %s configured failed", printer_id)
        if client is not None:
            try:
                alarms = client.get_alarms()
            except Exception:
                logger.exception("Reading alarms failed for printer %s", printer_id)   # never let it break telemetry
            else:
                await event_bus.publish(AlarmsReported(printer_id=printer_id, alarms=alarms))
        if self._on_state_broadcast:
            normalized = self.get_normalized_state(printer_id)
            await self._on_state_broadcast("printer_state", normalized)

    async def on_alarms(self, printer_id: PrinterId, alarms: list) -> None:
        """Feed the printer's current problems to the alarm history. Never lets an alarm failure break telemetry."""
        if self._session_factory is None:
            return
        try:
            from .alarms import tracker
            await tracker.observe(
                self._session_factory, printer_id, alarms, self._on_state_broadcast,
                refresh=lambda: self._clients[printer_id].get_alarms() if printer_id in self._clients else [])
        except Exception:
            logger.exception("Alarm update failed for printer %s", printer_id)

    async def on_print_complete(self, printer_id: PrinterId, vendor_state: object) -> None:
        from . import print_start
        job_id: JobId | None = None
        self.set_awaiting_plate_clear(printer_id, True)          # at once, before any await: nothing may start onto this plate
        if self._session_factory:
            # Which job finished is settled now: by the time the lock is free, the printer can be on the next one.
            async with self._session_factory() as session:
                from ..models import Job
                job_id = (await session.execute(select(Job.id).where(Job.status == JobStatus.PRINTING, Job.assigned_printer_id == printer_id)
                                                .limit(1))).scalar_one_or_none()
            # Under the start lock, which a plate clear holds too: one landing between the two writes would leave the database
            # saying "held" and memory "clear".
            async with print_start.lock_for(printer_id), self._session_factory() as session:
                from ..models import Printer
                self.set_awaiting_plate_clear(printer_id, True)
                printer = await session.get(Printer, printer_id)
                if printer:
                    printer.awaiting_plate_clear = True
                    await session.commit()
        if self._on_job_complete and job_id is not None:
            await self._on_job_complete(printer_id, job_id)
        if self._on_state_broadcast:
            normalized = self.get_normalized_state(printer_id)
            await self._on_state_broadcast("plate_clear_required", {"printer_id": printer_id})
            await self._on_state_broadcast("printer_state", normalized)

    async def on_filament_change(self, printer_id: PrinterId, trays: list) -> None:
        """Filament report → persist the printer's `loaded_filaments` from the
        auto-detected trays. User-set per-slot mappings (`filament_profile`,
        `inventory`, legacy binding key) are preserved by slot across filament reports; slots no
        longer reported drop with their mappings."""
        if self._session_factory:
            async with self._session_factory() as session:
                from ..models import Printer
                printer = await session.get(Printer, printer_id)
                if printer is not None:
                    if printer.topology is not None:
                        # Neutral topology reports own position ordering and empty placeholders.
                        # Do not replace them with a legacy occupied-tray-only list.
                        return
                    prev_by_slot = {
                        f.get("slot"): f for f in (printer.loaded_filaments or [])
                    }
                    merged = []
                    for tray in trays:
                        tray = {**tray, "reported": True}          # hardware facts: the tuple may now conflict with a bound spool
                        prev = prev_by_slot.get(tray.get("slot"))
                        if prev is not None:
                            # Keep EVERY Themis-owned key (profile, spool binding, inventory ref), not just two named ones:
                            # a hardware report only carries hardware facts and must never wipe a link.
                            tray = inventory_refs.preserve_slot_keys(prev, tray)
                        merged.append(tray)
                    slots_changed = _slots_signature(merged) != _slots_signature(printer.loaded_filaments or [])
                    printer.loaded_filaments = merged
                    await session.commit()
                    if slots_changed and self._on_connectivity is not None:
                        try:
                            await self._on_connectivity(printer_id, "slots", False)   # a job may now match (or stop matching) this printer
                        except Exception:
                            logger.exception("Connectivity handler failed for printer %s", printer_id)
        if self._on_state_broadcast:
            try:
                await self._on_state_broadcast("printer_state", self.get_normalized_state(printer_id))
            except Exception:
                logger.exception("Failed to broadcast after filament change for printer %s", printer_id)

    async def on_topology_change(self, printer_id: PrinterId) -> None:
        if not self._session_factory:
            return
        from .printer_topology import refresh_device
        try:
            async with self._session_factory() as session:
                await refresh_device(session, printer_id)
        except Exception:
            logger.exception("Could not refresh topology for printer %s", printer_id)

    def connect_printer(self, printer_id: PrinterId, client: AbstractPrinterClient) -> None:
        reason = dormant_reason(self._printer_plugin.get(printer_id))
        if reason is not None:
            raise ValueError(reason)
        self.register_client(printer_id, client)
        loop = self._loop

        if loop is None:
            logger.warning("connect_printer called before set_loop — callbacks will be disabled")

        async def _on_state(state: object) -> None:
            await event_bus.publish(PrinterStateChanged(printer_id=printer_id, state=state))

        async def _on_complete(state: object) -> None:
            await event_bus.publish(PrintCompleted(printer_id=printer_id, state=state))

        async def _on_filaments(trays: list[dict[str, Any]]) -> None:
            await event_bus.publish(FilamentsChanged(printer_id=printer_id, slots=trays))

        # Assign async functions directly — clients call run_coroutine_threadsafe on them
        client._on_state_change = _on_state
        client._on_print_complete = _on_complete
        if hasattr(client, "_on_filament_change"):
            client._on_filament_change = _on_filaments
        async def _on_topology() -> None:
            await self.on_topology_change(printer_id)
        client.subscribe_topology(_on_topology)
        client.connect(loop=loop)

    def disconnect_printer(self, printer_id: PrinterId) -> None:
        self._offline_since.pop(printer_id, None)
        self._dead.discard(printer_id)
        client = self._clients.pop(printer_id, None)
        if client:
            client.disconnect()
        from .camera_hub import hub as _camera_hub
        _camera_hub.forget(printer_id)               # end its shared camera stream and drop cached frames
        from .alarms import tracker
        tracker.forget(printer_id)


printer_manager = PrinterManager()
