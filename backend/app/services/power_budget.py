"""Staggered starts under a power budget (BIZ-412).

Several beds heating together can trip a home circuit, so Themis delays starts so that at most
`queue_config.max_heating_printers` printers (or `max_heating_watts` watts of heaters) are in their heat-up phase at once,
per `printers.power_circuit` (printers with no circuit share one default circuit). Both limits 0 = off (the default).

A printer enters the heat-up phase when the queue reserves a slot for its start (`try_reserve`, before the upload) and
leaves it (`refresh`) when:

* its bed reaches the target it reports (`temperatures.bed_target`; not every vendor reports one),
* it reports print progress (a layer or a percentage) — the heaters are past their peak by then,
* it is idle again well after the start was sent (the start didn't take, or the print already ended), or
* `heating_timeout_minutes` passed since the start was sent.

State is in memory: after a restart nothing is heating, which at worst lets one round of starts through early.
Brand-neutral: only the normalized live state is read, so no plugin has to know about the budget.
"""
from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..ids import JobId, PrinterId
from ..models import Job, QueueConfig

WAITING_REASON = "Waiting for power slot"
DEFAULT_HEAT_WATTS = 350          # a printer with no estimate counts as this much against a watts budget
BED_TOLERANCE_C = 3.0             # bed within this of its target = heated
IDLE_GRACE_S = 90.0               # a printer still idle this long after its start was sent isn't heating


_PrinterLike = Any                # a Printer row (or anything with `power_circuit` and `heat_watts`)


@dataclass(frozen=True)
class Budget:
    max_printers: int = 0
    max_watts: int = 0
    timeout_minutes: int = 15

    @property
    def enabled(self) -> bool:
        return self.max_printers > 0 or self.max_watts > 0


@dataclass
class _Heating:
    since: float                  # monotonic: the reservation, then the moment the start was sent
    sent: bool = False


_heating: dict[PrinterId, _Heating] = {}
_waiting: dict[JobId, str] = {}


async def budget(session: AsyncSession) -> Budget:
    cfg = await session.get(QueueConfig, 1)
    if cfg is None:
        return Budget()
    return Budget(cfg.max_heating_printers or 0, cfg.max_heating_watts or 0, cfg.heating_timeout_minutes or 15)


def watts_of(printer: _PrinterLike) -> int:
    return printer.heat_watts if printer.heat_watts and printer.heat_watts > 0 else DEFAULT_HEAT_WATTS


def heating_ids() -> list[PrinterId]:
    return sorted(_heating)


def _peers(printer_id: PrinterId, printers: Mapping[PrinterId, _PrinterLike]) -> list[PrinterId]:
    """Printers heating on the same circuit as `printer_id` (a heating printer missing from `printers` counts as default)."""
    me = printers.get(printer_id)
    circuit = me.power_circuit if me is not None else None
    out = []
    for pid in _heating:
        if pid == printer_id:
            continue
        other = printers.get(pid)
        if (other.power_circuit if other is not None else None) == circuit:
            out.append(pid)
    return out


def slot_free(printer_id: PrinterId, printers: Mapping[PrinterId, _PrinterLike], b: Budget) -> bool:
    """Whether `printer_id` may start heating now. A lone printer always may, even above a watts budget on its own."""
    if not b.enabled or printer_id in _heating:
        return True
    peers = _peers(printer_id, printers)
    if b.max_printers and len(peers) >= b.max_printers:
        return False
    if b.max_watts and peers:
        me = printers.get(printer_id)
        used = sum(watts_of(p) for pid in peers if (p := printers.get(pid)) is not None) \
            + DEFAULT_HEAT_WATTS * sum(1 for pid in peers if pid not in printers)
        if used + (watts_of(me) if me is not None else DEFAULT_HEAT_WATTS) > b.max_watts:
            return False
    return True


def try_reserve(printer_id: PrinterId, printers: Mapping[PrinterId, _PrinterLike], b: Budget) -> bool:
    """Take a heating slot for a start about to happen. No await between the check and the take, so two starts on the
    event loop can't both see the last slot free."""
    if not slot_free(printer_id, printers, b):
        return False
    if b.enabled:
        _heating[printer_id] = _Heating(time.monotonic())
    return True


def started(printer_id: PrinterId) -> None:
    """The start was sent: the heat-up clock (timeout, idle grace) runs from now."""
    h = _heating.get(printer_id)
    if h is not None:
        h.since, h.sent = time.monotonic(), True


def release(printer_id: PrinterId) -> None:
    _heating.pop(printer_id, None)


def release_unsent(printer_id: PrinterId) -> None:
    """The start this slot was reserved for didn't happen (parked, failed upload or start): give the slot back."""
    h = _heating.get(printer_id)
    if h is not None and not h.sent:
        _heating.pop(printer_id, None)


def heat_done(state: Mapping[str, Any], *, idle: bool, h: _Heating, now: float, timeout_s: float) -> bool:
    if not h.sent:
        return False              # still uploading: released by the caller if the start never happens
    elapsed = now - h.since
    if elapsed >= timeout_s:
        return True
    if idle:
        # An idle printer's progress / layer / bed readings are the previous print's (a finished print keeps reporting
        # 100% until the new one's first report): only a printer that reports it is working ends its heat-up early.
        return elapsed >= IDLE_GRACE_S
    try:
        if float(state.get("progress") or 0) > 0 or int(state.get("layer_num") or 0) >= 1:
            return True
    except (TypeError, ValueError):
        pass
    temps = state.get("temperatures") or {}
    if isinstance(temps, Mapping):
        target, bed = temps.get("bed_target"), temps.get("bed")
        if isinstance(target, (int, float)) and isinstance(bed, (int, float)) and target > 0 \
                and bed >= target - BED_TOLERANCE_C:
            return True
    return False


class _Manager(Protocol):
    def get_all_printer_ids(self) -> Any: ...
    def get_client(self, printer_id: PrinterId) -> Any: ...
    def get_normalized_state(self, printer_id: PrinterId) -> dict[str, Any]: ...


def refresh(mgr: _Manager, b: Budget, *, now: float | None = None) -> bool:
    """End the heat-up phase of every printer that finished it; True if a slot freed (the caller wakes the queue)."""
    now = time.monotonic() if now is None else now
    known = set(mgr.get_all_printer_ids())
    freed = False
    for pid, h in list(_heating.items()):
        if pid not in known:
            done = True
        else:
            try:
                client = mgr.get_client(pid)
                done = heat_done(mgr.get_normalized_state(pid), idle=bool(getattr(client, "is_idle", False)), h=h, now=now,
                                 timeout_s=max(1, b.timeout_minutes) * 60.0)
            except Exception:
                done = h.sent and now - h.since >= max(1, b.timeout_minutes) * 60.0
        if done:
            _heating.pop(pid, None)
            freed = True
    return freed


def mark_waiting(job_id: JobId) -> None:
    _waiting[job_id] = WAITING_REASON


def clear_waiting() -> None:
    _waiting.clear()


def job_waiting_reason(job: Job) -> str | None:
    """Why a `sliced` job isn't starting, as the queue shows it: held on a warning, else no heating slot."""
    if job.status == JobStatus.SLICED and job.warning_held:
        return "Held: slicer warning"
    return waiting_reason(job.id)


def waiting_reason(job_id: JobId) -> str | None:
    return _waiting.get(job_id)


def reset() -> None:
    """Tests: forget all heating and waiting state."""
    _heating.clear()
    _waiting.clear()
