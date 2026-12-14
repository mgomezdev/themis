from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import require_scope
from ..schemas.fleet import FleetAnalyticsOut, FleetForecastOut, FleetPrinterOut
from ...database import get_session
from ...ids import PrinterId
from ...models import Printer
from ...services import fleet_analytics, forecast, schedules
from ...services.printer_identity import dormant_reason
from ...services.printer_manager import printer_manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/fleet", tags=["fleet"], dependencies=[Depends(require_scope("fleet:read"))])

_OFFLINE_STATE: dict[str, object] = {
    "connected": False,
    "state": "unknown",
    "progress": 0,
    "remaining_time": 0,
    "layer_num": None,
    "total_layers": None,
    "temperatures": {},
    "capabilities": {},
    "current_print": None,
}


def _fleet_dict(p: Printer) -> dict:
    base = {
        "id": p.id,
        "name": p.name,
        "printer_type": p.printer_type,
        "enabled": p.enabled,
        "queue_on": p.queue_on,
        "queue_paused_reason": p.queue_paused_reason,
        "hold_kind": p.hold_kind,                 # BIZ-414: a hold Themis placed (resume via POST /printers/{id}/resume-hold)
        "configured": p.configured,
        "config_error": p.config_error,
        "awaiting_plate_clear": p.awaiting_plate_clear,
        "no_snapshots_while_idle": p.no_snapshots_while_idle,
        "schedule_id": p.schedule_id,
        "schedule_paused": bool(p.schedule_paused),
        "loaded_filaments": p.loaded_filaments or [],
        "topology": p.topology,
        "topology_revision": p.topology_revision,
        "topology_error": p.topology_error,
        "plugin_id": p.plugin_id,
        "dormant": dormant_reason(p.plugin_id) is not None,
        "dormant_reason": dormant_reason(p.plugin_id),
    }
    client = printer_manager._clients.get(p.id)
    if client and client.connected:
        try:
            live = printer_manager.get_normalized_state(p.id)
        except Exception:
            logger.exception("Failed to get normalized state for printer %s", p.id)
            live = dict(_OFFLINE_STATE)
    else:
        live = dict(_OFFLINE_STATE)
    live.pop("awaiting_plate_clear", None)
    return {**base, **live}


@router.get("", summary="Fleet live state", response_model=list[FleetPrinterOut], response_model_exclude_unset=True)
async def list_fleet(session: AsyncSession = Depends(get_session)) -> list[dict]:
    """All printers with live telemetry (temperatures, progress, print state) merged in.
    Offline or disconnected printers return a zeroed-out state block."""
    result = await session.execute(select(Printer))
    from ...models import PrinterAlarm
    from ...services.alarms import rank
    badge: dict[int, tuple[int, str]] = {}
    for pid, sev, n in (await session.execute(
        select(PrinterAlarm.printer_id, PrinterAlarm.severity, func.count())
        .where(PrinterAlarm.resolved_at.is_(None), PrinterAlarm.acknowledged_at.is_(None))
        .group_by(PrinterAlarm.printer_id, PrinterAlarm.severity)
    )).all():
        count, worst = badge.get(pid, (0, "info"))
        badge[pid] = (count + n, sev if rank(sev) > rank(worst) else worst)
    from ...services import part_waivers
    waived = await part_waivers.counts(session)
    fleet = await part_waivers.fleet_limits(session)
    printers = list(result.scalars().all())
    from ...services import printer_holds
    holds = await printer_holds.reasons(session, printers)
    out = []
    for p in printers:
        count, worst = badge.get(p.id, (0, None))
        n = waived.get(p.id, 0)
        out.append({**_fleet_dict(p), "alarm_count": count, "alarm_severity": worst,
                    # BIZ-365: waived parts, and whether that reached the printer's flag (wash/maintain) or stop threshold
                    "waived_parts": n, "waiver_flag": part_waivers.flagged(p, n, fleet), "waiver_stopped": part_waivers.stopped(p, n, fleet),
                    "holds": holds.get(p.id, [])})        # BIZ-413/414: why it claims no queue work with its queue on
    return out


def _live_or_none(pid: int) -> dict | None:
    printer_id = PrinterId(pid)
    client = printer_manager._clients.get(printer_id)
    if not (client and client.connected):
        return None
    try:
        return printer_manager.get_normalized_state(printer_id)
    except Exception:
        logger.exception("Failed to get normalized state for printer %s", printer_id)
        return None


@router.get("/forecast", summary="Fleet timeline forecast", response_model=FleetForecastOut)
async def fleet_forecast(session: AsyncSession = Depends(get_session)) -> dict:
    """One lane per enabled printer for the next 48 h: its current job, the queued jobs where they are expected to run,
    and the time it can't start work (off schedule, queue off). An estimate, rebuilt on each call: see
    `app/services/forecast.py`."""
    return await forecast.build(session, schedules.utcnow(), _live_or_none,
                                lambda pid: printer_manager.is_dead(PrinterId(pid)))


@router.get(
    "/analytics",
    summary="Fleet analytics over a date range",
    response_model=FleetAnalyticsOut,
    responses={422: {"description": "Inverted or over-long date range"}},
)
async def fleet_analytics_summary(
    start: Optional[date] = Query(None, description="First day (UTC), inclusive. Default: 29 days before `end`."),
    end: Optional[date] = Query(None, description="Last day (UTC), inclusive. Default: today (UTC)."),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Success rate, print time, filament use and cost — fleet-wide, per printer and per material — for jobs
    that reached a terminal state in the range. Definitions: `app/services/fleet_analytics.py`."""
    end = end or datetime.now(timezone.utc).date()
    start = start or end - timedelta(days=29)
    try:
        return await fleet_analytics.compute(session, start, end)
    except ValueError as e:
        raise HTTPException(422, str(e))
