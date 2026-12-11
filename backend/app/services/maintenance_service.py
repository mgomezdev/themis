"""Maintenance-item due-status computation and printer vendor/model resolution."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import slicer_profiles
from ..ids import PrinterId
from ..models import MaintenanceHistory, MaintenanceItem, MaintenanceTrigger, Printer, PrinterMaintenanceState

_CALENDAR_DAYS = {"hours": 1 / 24, "days": 1.0, "weeks": 7.0, "months": 30.0}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_vendor_model(profile_name: str | None, catalog: list[dict]) -> tuple[str, str] | None:
    """Match a printer's resolved machine profile (model mapping or override, BIZ-294) against the machine catalog
    (GET /printers/orca-machine-catalog shape: {name, vendor, printer_model, nozzle})
    to get (vendor, printer_model). Returns None if unset or not found."""
    if not profile_name:
        return None
    for entry in catalog:
        if entry.get("name") == profile_name:
            return entry.get("vendor") or "", entry.get("printer_model") or ""
    return None


def item_applies_to_printer(item: MaintenanceItem, resolved: tuple[str, str] | None) -> bool:
    if item.scope == "general":
        return True
    if resolved is None:
        return False
    return item.machine_vendor == resolved[0] and item.machine_model == resolved[1]


async def _get_or_init_state(
    session: AsyncSession, printer: Printer, item: MaintenanceItem
) -> PrinterMaintenanceState:
    state = (await session.execute(
        select(PrinterMaintenanceState).where(
            PrinterMaintenanceState.printer_id == printer.id,
            PrinterMaintenanceState.maintenance_item_id == item.id,
        )
    )).scalar_one_or_none()
    if state is None:
        # No maintenance has ever been logged for this (printer, item) pair —
        # baseline starts at zero so lifetime counters accrue toward the
        # threshold from the printer's very first job, not from "whenever we
        # first computed due-status."
        state = PrinterMaintenanceState(
            printer_id=printer.id,
            maintenance_item_id=item.id,
            # last_done_at starts at "now" (unlike the job/time baselines
            # above) — a freshly added calendar-based item shouldn't appear
            # instantly overdue.
            last_done_at=_now(),
            baseline_job_count=0,
            baseline_print_seconds=0,
        )
        session.add(state)
        await session.flush()
    return state


def _elapsed(trigger: MaintenanceTrigger, printer: Printer, state: PrinterMaintenanceState, now: datetime) -> float:
    """How much of the trigger's own unit has passed since the last service (days/weeks/... for calendar, print hours,
    jobs)."""
    if trigger.trigger_type == "calendar":
        days = (now - datetime.fromisoformat(state.last_done_at)).total_seconds() / 86400
        return days / _CALENDAR_DAYS.get(trigger.unit or "days", 1.0)
    if trigger.trigger_type == "job_time":
        return (printer.lifetime_print_seconds - state.baseline_print_seconds) / 3600
    if trigger.trigger_type == "job_count":
        return float(printer.lifetime_job_count - state.baseline_job_count)
    return 0.0


def _unit_label(trigger: MaintenanceTrigger) -> str:
    if trigger.trigger_type == "calendar":
        return trigger.unit or "days"
    return "print hours" if trigger.trigger_type == "job_time" else "jobs"


def _amount(value: float) -> str:
    return f"{value:.0f}" if abs(value - round(value)) < 0.05 else f"{value:.1f}"


def _trigger_due(trigger: MaintenanceTrigger, printer: Printer, state: PrinterMaintenanceState) -> bool:
    return _elapsed(trigger, printer, state, datetime.now(timezone.utc)) >= trigger.amount


@dataclass(frozen=True)
class ItemVerdict:
    """One (printer, item) evaluation. `overdue` is the most-overdue trigger in words ("3 jobs past due"); `escalated` =
    a `can_hold` item past some trigger's hold threshold; `held` = escalated and not snoozed."""
    due: bool
    overdue: str | None
    escalated: bool
    held: bool
    snoozed_until: str | None

    def hold_reason(self, item_name: str) -> str:
        return f"Maintenance overdue: {item_name} ({self.overdue})"


def evaluate(item: MaintenanceItem, triggers: list[MaintenanceTrigger], printer: Printer, state: PrinterMaintenanceState,
             now: datetime | None = None) -> ItemVerdict:
    now = now or datetime.now(timezone.utc)
    due, escalated = False, False
    worst: tuple[float, str] | None = None            # (overdue as a fraction of the trigger amount, words)
    for t in triggers:
        elapsed = _elapsed(t, printer, state, now)
        if elapsed < t.amount:
            continue
        due = True
        past = elapsed - t.amount
        if item.can_hold and past >= (t.hold_after or 0):
            escalated = True
        ratio = past / t.amount if t.amount else past
        if worst is None or ratio > worst[0]:
            worst = (ratio, f"{_amount(past)} {_unit_label(t)} past due" if past > 0 else "due now")
    snoozed = state.snoozed_until if state.snoozed_until and datetime.fromisoformat(state.snoozed_until) > now else None
    return ItemVerdict(due=due, overdue=worst[1] if worst else None, escalated=escalated,
                       held=escalated and snoozed is None, snoozed_until=snoozed)


def machine_catalog_from_cache() -> list[dict]:
    """The machine catalog rows `resolve_vendor_model` needs, from the in-memory catalog cache only (never fetches): the
    queue loop must not wait on the slicer. Empty when no catalog is cached (model-scoped items then match no printer)."""
    from .catalog_service import cached_catalog
    cat = cached_catalog()
    if cat is None:
        return []
    return [{"name": m.name, "vendor": m.raw.get("manufacturer") or "", "printer_model": m.raw.get("model") or ""}
            for m in cat.machines if m.name]


async def holds(session: AsyncSession, printers: list[Printer], catalog: list[dict] | None = None) -> dict[PrinterId, str]:
    """BIZ-413: printers a maintenance item currently holds → the reason (the first held item). Read-only: a (printer, item)
    pair with no state row yet is evaluated against the baseline `_get_or_init_state` would create (counters from zero,
    calendar from now), so the answer matches `compute_due_status`."""
    items = list((await session.execute(
        select(MaintenanceItem).where(MaintenanceItem.enabled.is_(True), MaintenanceItem.can_hold.is_(True)))).scalars().all())
    if not items or not printers:
        return {}
    item_ids = [i.id for i in items]
    triggers: dict[int, list[MaintenanceTrigger]] = {}
    for t in (await session.execute(
            select(MaintenanceTrigger).where(MaintenanceTrigger.maintenance_item_id.in_(item_ids)))).scalars().all():
        triggers.setdefault(t.maintenance_item_id, []).append(t)
    states = {(s.printer_id, s.maintenance_item_id): s for s in (await session.execute(
        select(PrinterMaintenanceState).where(PrinterMaintenanceState.maintenance_item_id.in_(item_ids)))).scalars().all()}
    needs_model = any(i.scope != "general" for i in items)
    catalog = catalog if catalog is not None else (machine_catalog_from_cache() if needs_model else [])
    profiles = await slicer_profiles.resolve_many(session, list(printers)) if needs_model else {}
    out: dict[PrinterId, str] = {}
    for printer in printers:
        resolved = resolve_vendor_model(profiles[printer.id].profile, catalog) if needs_model else None
        for item in items:
            if not item_applies_to_printer(item, resolved):
                continue
            state = states.get((printer.id, item.id)) or PrinterMaintenanceState(
                printer_id=printer.id, maintenance_item_id=item.id, last_done_at=_now(),
                baseline_job_count=0, baseline_print_seconds=0)
            verdict = evaluate(item, triggers.get(item.id, []), printer, state)
            if verdict.held:
                out[printer.id] = verdict.hold_reason(item.name)
                break
    return out


async def compute_due_status(
    session: AsyncSession,
    printers: list[Printer],
    items: list[MaintenanceItem],
    triggers_by_item: dict[int, list[MaintenanceTrigger]],
    catalog: list[dict],
) -> list[dict]:
    """One row per (printer, applicable item):
    {printer_id, printer_name, item_id, item_name, due, last_done_at}.

    Side effect: commits the session. Lazily creating a PrinterMaintenanceState
    row for a (printer, item) pair that's never been evaluated before requires
    persisting it, so this function commits before returning — callers should
    not have unrelated uncommitted changes pending on the same session.
    """
    rows: list[dict] = []
    profiles = await slicer_profiles.resolve_many(session, list(printers))
    for printer in printers:
        resolved = resolve_vendor_model(profiles[printer.id].profile, catalog)
        for item in items:
            if not item.enabled or not item_applies_to_printer(item, resolved):
                continue
            state = await _get_or_init_state(session, printer, item)
            verdict = evaluate(item, triggers_by_item.get(item.id, []), printer, state)
            rows.append({
                "printer_id": printer.id,
                "printer_name": printer.name,
                "item_id": item.id,
                "item_name": item.name,
                "due": verdict.due,
                "last_done_at": state.last_done_at,
                "can_hold": bool(item.can_hold),
                "overdue": verdict.overdue,
                "held": verdict.held,
                "hold_reason": verdict.hold_reason(item.name) if verdict.escalated else None,
                "snoozed_until": verdict.snoozed_until,
            })
    await session.commit()
    return rows


async def mark_done(session: AsyncSession, printer: Printer, item: MaintenanceItem,
                    note: str | None = None) -> PrinterMaintenanceState:
    """Resets the item's baselines, ends any hold and snooze, and records the service in `maintenance_history`."""
    state = await _get_or_init_state(session, printer, item)
    state.last_done_at = _now()
    state.baseline_job_count = printer.lifetime_job_count
    state.baseline_print_seconds = printer.lifetime_print_seconds
    state.snoozed_until = None
    session.add(MaintenanceHistory(printer_id=printer.id, maintenance_item_id=item.id, done_at=state.last_done_at,
                                   note=(note or "").strip() or None, print_seconds=printer.lifetime_print_seconds,
                                   job_count=printer.lifetime_job_count))
    await session.commit()
    return state


async def snooze(session: AsyncSession, printer: Printer, item: MaintenanceItem, hours: float) -> PrinterMaintenanceState:
    """Lift the item's hold on `printer` for `hours`; it comes back when the snooze ends if the item is still not done."""
    state = await _get_or_init_state(session, printer, item)
    state.snoozed_until = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
    await session.commit()
    return state


async def history(session: AsyncSession, printer_id: PrinterId, item_id: int | None = None) -> list[MaintenanceHistory]:
    stmt = select(MaintenanceHistory).where(MaintenanceHistory.printer_id == printer_id)
    if item_id is not None:
        stmt = stmt.where(MaintenanceHistory.maintenance_item_id == item_id)
    return list((await session.execute(
        stmt.order_by(MaintenanceHistory.done_at.desc(), MaintenanceHistory.id.desc()))).scalars().all())


COMMON_MAINTENANCE_TEMPLATES: list[dict] = [
    {
        "name": "Wash build plate",
        "description": "Wash with warm water and dish soap (or an IPA wipe for PEI) to keep first-layer adhesion consistent.",
        "triggers": [{"trigger_type": "job_count", "amount": 10, "unit": None}],
    },
    {
        "name": "Clean nozzle / hotend",
        "description": "Cold-pull or brass-brush the nozzle tip to clear carbon buildup.",
        "triggers": [
            {"trigger_type": "job_count", "amount": 25, "unit": None},
            {"trigger_type": "calendar", "amount": 1, "unit": "months"},
        ],
    },
    {
        "name": "Lubricate linear rails / rods",
        "description": "Apply a thin coat of PTFE or lithium grease to all linear motion rails/rods.",
        "triggers": [
            {"trigger_type": "job_time", "amount": 100, "unit": None},
            {"trigger_type": "calendar", "amount": 3, "unit": "months"},
        ],
    },
    {
        "name": "Check belt tension",
        "description": "Pluck each belt and listen for a consistent, taut tone; re-tension as needed.",
        "triggers": [{"trigger_type": "calendar", "amount": 2, "unit": "months"}],
    },
    {
        "name": "Inspect / replace PTFE tube",
        "description": "Check the PTFE tube for scoring or a burnt/darkened end; replace if worn.",
        "triggers": [
            {"trigger_type": "job_time", "amount": 250, "unit": None},
            {"trigger_type": "calendar", "amount": 6, "unit": "months"},
        ],
    },
    {
        "name": "Clean cooling fans",
        "description": "Blow out dust from the part-cooling, hotend, and chamber fans.",
        "triggers": [{"trigger_type": "calendar", "amount": 3, "unit": "months"}],
    },
    {
        "name": "Inspect nozzle for wear",
        "description": "Check nozzle orifice roundness, especially after printing abrasive (CF/GF) filament.",
        "triggers": [
            {"trigger_type": "job_time", "amount": 150, "unit": None},
            {"trigger_type": "job_count", "amount": 50, "unit": None},
        ],
    },
    {
        "name": "Check for firmware / software updates",
        "description": "Check the vendor app or Themis printer settings for a pending firmware update.",
        "triggers": [{"trigger_type": "calendar", "amount": 1, "unit": "months"}],
    },
    {
        "name": "Calibrate bed level / flow",
        "description": "Run the printer's bed-leveling and flow-calibration routine.",
        "triggers": [{"trigger_type": "job_count", "amount": 20, "unit": None}],
    },
    {
        "name": "Clean chamber filter / activated carbon",
        "description": "Replace or rinse the enclosure's carbon/HEPA filter (enclosed or AMS-equipped printers).",
        "triggers": [{"trigger_type": "calendar", "amount": 2, "unit": "months"}],
    },
]
