"""Live printer controls: reconnect, pause / resume / stop, light, fans, temperatures, jog and home.

Part of the `printers` routes: registered on the same `router` and imported at the bottom of printers.py.
What tests replace on that module (_LIST_TIMEOUT_S, _MAX_DIRECT_UPLOAD_BYTES, _discovery_lock, _discovery_network, _fetch_sidecar_catalog, _get_connected_client, _set_plate_gate, create_client, printer_manager, queue_engine) is read as `_printers.<name>` at call time, so one patch
point covers every printers route.
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import require_scope
from ...database import get_session
from ...models import Job, Printer
from ...services import printer_holds, printer_setup

from . import printers as _printers
from .printers import (  # noqa: I001
    BedTempBody,
    ChamberTempBody,
    FanBody,
    HomeBody,
    JogBody,
    JogZBody,
    LightBody,
    NozzleTempBody,
    ToolBody,
    _get_or_404,
    router,
)
from ...enums import JobStatus
from ..schemas.jobs import PrinterDispatchOut
from ..schemas.printer_controls import OkOut
from ...ids import PrinterId
from ...services.abstract_printer_client import AbstractPrinterClient


@router.post(
    "/{printer_id}/reconnect",
    summary="Reconnect printer",
    response_model=OkOut,
    responses={
        404: {"description": "Printer not found"},
        503: {"description": "Connection attempt failed"},
    },
    dependencies=[Depends(require_scope("printers:control"))],
)
async def reconnect_printer(
    printer_id: PrinterId,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Disconnect the current session and open a fresh connection. 409 while a required connection field is missing (nothing is
    sent with a blank credential)."""
    printer = await _get_or_404(printer_id, session)
    missing = printer_setup.missing_required(printer_setup.fields_for(printer), printer.connection_config or {})
    if missing:
        raise HTTPException(409, printer_setup.missing_reason(missing))
    _printers.printer_manager.disconnect_printer(printer_id)
    try:
        client = _printers.create_client(printer)
        _printers.printer_manager.connect_printer(printer_id, client)
    except Exception as exc:
        raise HTTPException(503, f"Failed to connect: {exc}")
    return {"ok": True}


@router.post(
    "/{printer_id}/pause",
    summary="Pause print",
    response_model=OkOut,
    responses={
        404: {"description": "Printer not found"},
        502: {"description": "Printer rejected the command (the detail gives its reason when known)"},
        503: {"description": "Printer not connected"},
    },
    dependencies=[Depends(require_scope("printers:control"))],
)
async def pause_printer(
    printer_id: PrinterId,
    session: AsyncSession = Depends(get_session),
) -> dict:
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    return _ok_or_502(await asyncio.to_thread(client.pause_print))


@router.post(
    "/{printer_id}/resume",
    summary="Resume print",
    response_model=OkOut,
    responses={
        404: {"description": "Printer not found"},
        502: {"description": "Printer rejected the command (the detail gives its reason when known)"},
        503: {"description": "Printer not connected"},
    },
    dependencies=[Depends(require_scope("printers:control"))],
)
async def resume_printer(
    printer_id: PrinterId,
    session: AsyncSession = Depends(get_session),
) -> dict:
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    return _ok_or_502(await asyncio.to_thread(client.resume_print))


@router.post(
    "/{printer_id}/stop",
    summary="Stop print",
    response_model=OkOut,
    responses={
        404: {"description": "Printer not found"},
        502: {"description": "Printer rejected the command (the detail gives its reason when known)"},
        503: {"description": "Printer not connected"},
    },
    dependencies=[Depends(require_scope("printers:control"))],
)
async def stop_printer(
    printer_id: PrinterId,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Stop the active print and cancel any Themis job the printer was physically running."""
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    # A refused stop (False, or CommandRejected -> 502 with the printer's reason) leaves the job as it is: the print is still running.
    _ok_or_502(await asyncio.to_thread(client.stop_print))
    # Reconcile any Themis job this printer was physically running so it doesn't
    # stay stuck "printing" after the machine is stopped.
    from datetime import datetime, timezone
    result = await session.execute(
        select(Job).where(
            Job.assigned_printer_id == printer_id,
            Job.status.in_([JobStatus.SLICING, JobStatus.PRINTING, JobStatus.PAUSED, JobStatus.UPLOADING]),
        )
    )
    now = datetime.now(timezone.utc).isoformat()
    printer = await session.get(Printer, printer_id)
    for job in result.scalars().all():
        if job.status in (JobStatus.PRINTING, JobStatus.PAUSED):     # a started print: settle the attempt's usage (BIZ-366 v2)
            from ...services import completion_events
            await completion_events.enqueue_attempt_ended(session, job.id, printer_id, result="cancelled",
                                                          loaded_filaments=printer.loaded_filaments if printer else None)
        job.status = JobStatus.CANCELLED
        job.assigned_printer_id = None
        job.queue_position = None
        job.updated_at = now
    await session.commit()
    from ...eventing.hub import hub as _hub
    _hub.wake()                                  # deliver a `job.attempt_ended` written above
    _printers.queue_engine.cancel_slice(printer_id=printer_id)    # and a slice being made for it (cancel <-> stop, BIZ-295)
    return {"ok": True}


@router.post(
    "/{printer_id}/light",
    summary="Set chamber light",
    response_model=OkOut,
    responses={
        404: {"description": "Printer not found"},
        409: {"description": "This printer has no chamber light"},
        502: {"description": "Printer rejected the command (the detail gives its reason when known)"},
        503: {"description": "Printer not connected"},
    },
    dependencies=[Depends(require_scope("printers:control"))],
)
async def set_light(
    printer_id: PrinterId,
    body: LightBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "chamber_light", "a chamber light")
    return _ok_or_502(await asyncio.to_thread(client.set_chamber_light, body.on))


@router.post(
    "/{printer_id}/jog-z",
    summary="Jog Z axis",
    response_model=OkOut,
    responses={
        404: {"description": "Printer not found"},
        502: {"description": "Printer rejected the command (the detail gives its reason when known)"},
        503: {"description": "Printer not connected"},
    },
    dependencies=[Depends(require_scope("printers:control"))],
)
async def jog_z(
    printer_id: PrinterId,
    body: JogZBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    return _ok_or_502(await asyncio.to_thread(client.jog_z, body.distance_mm))


@router.post(
    "/{printer_id}/fan",
    summary="Set fan speed",
    response_model=OkOut,
    responses={
        404: {"description": "Printer not found"},
        409: {"description": "This printer has no fan control"},
        422: {"description": "Invalid fan name"},
        502: {"description": "Printer rejected the command (the detail gives its reason when known)"},
        503: {"description": "Printer not connected"},
    },
    dependencies=[Depends(require_scope("printers:control"))],
)
async def set_fan(
    printer_id: PrinterId,
    body: FanBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Set fan speed (0–100 %) for `model`, `auxiliary`, or `box` fan."""
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "fan_control", "fan control")
    state = _printers.printer_manager.get_normalized_state(printer_id)
    model = int(state.get("fan_model", 0))
    aux = int(state.get("fan_aux", 0))
    box = int(state.get("fan_box", 0))
    if body.fan == "model":
        model = body.speed_pct
    elif body.fan == "auxiliary":
        aux = body.speed_pct
    elif body.fan == "box":
        box = body.speed_pct
    else:
        raise HTTPException(422, f"Invalid fan name: {body.fan!r}. Valid: model, auxiliary, box")
    return _ok_or_502(await asyncio.to_thread(client.set_fan_speeds, model, aux, box))


@router.post(
    "/{printer_id}/bed-temp",
    summary="Set bed temperature",
    response_model=OkOut,
    responses={
        404: {"description": "Printer not found"},
        502: {"description": "Printer rejected the command (the detail gives its reason when known)"},
        503: {"description": "Printer not connected"},
    },
    dependencies=[Depends(require_scope("printers:control"))],
)
async def set_bed_temp(
    printer_id: PrinterId,
    body: BedTempBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    return _ok_or_502(await asyncio.to_thread(client.set_bed_temp, body.celsius))


def _require_capability(client: AbstractPrinterClient, name: str, what: str) -> None:
    if not getattr(client.get_capabilities(), name, False):
        raise HTTPException(409, f"This printer does not support {what}")


def _require_not_printing(client: AbstractPrinterClient) -> None:
    """Motion and nozzle changes need a printer that is positively idle (the queue's own notion), not merely
    "not printing": states like Bambu's PREPARE (heating/levelling) are neither."""
    if client.is_printing or not client.is_idle:
        raise HTTPException(409, "Printer is busy; wait for it to be idle (or stop the print) first")


def _ok_or_502(result: object) -> dict:
    if not result:      # a plugin that knows why raises CommandRejected instead (502 with its reason, see main.py)
        raise HTTPException(502, "Printer rejected the command")
    return {"ok": True}


_CONSOLE_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"description": "Printer not found"},
    409: {"description": "Not supported by this printer, or the printer is printing"},
    502: {"description": "Printer rejected the command"},
    503: {"description": "Printer not connected"},
}


@router.post(
    "/{printer_id}/jog",
    summary="Jog an axis",
    response_model=OkOut,
    responses=_CONSOLE_RESPONSES,
    dependencies=[Depends(require_scope("printers:control"))],
)
async def jog_axis(printer_id: PrinterId, body: JogBody, session: AsyncSession = Depends(get_session)) -> dict:
    """Relative move of X, Y or Z by `distance_mm` (negative = other direction). X/Y need the `axis_jog`
    capability; refused while a print is running."""
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    if body.axis != "Z":
        _require_capability(client, "axis_jog", "X/Y jog")
    _require_not_printing(client)
    if body.axis == "Z":      # vendors with a native Z command (Elegoo SDCP) override jog_z, not jog
        return _ok_or_502(await asyncio.to_thread(client.jog_z, body.distance_mm))
    return _ok_or_502(await asyncio.to_thread(client.jog, body.axis, body.distance_mm))


@router.post(
    "/{printer_id}/home",
    summary="Home axes",
    response_model=OkOut,
    responses=_CONSOLE_RESPONSES,
    dependencies=[Depends(require_scope("printers:control"))],
)
async def home_printer(printer_id: PrinterId, body: HomeBody, session: AsyncSession = Depends(get_session)) -> dict:
    """Home all axes, or a single axis (needs the `home_axes` capability). Refused while printing."""
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_not_printing(client)
    if body.axes == "all":
        return _ok_or_502(await asyncio.to_thread(client.home))
    _require_capability(client, "home_axes", "single-axis homing")
    return _ok_or_502(await asyncio.to_thread(client.home_axes, body.axes))


@router.post(
    "/{printer_id}/nozzle-temp",
    summary="Set nozzle temperature",
    response_model=OkOut,
    responses=_CONSOLE_RESPONSES,
    dependencies=[Depends(require_scope("printers:control"))],
)
async def set_nozzle_temp(printer_id: PrinterId, body: NozzleTempBody, session: AsyncSession = Depends(get_session)) -> dict:
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "nozzle_temp", "a nozzle setpoint")
    _require_not_printing(client)      # M104 mid-print would cool the nozzle and ruin the print
    if body.tool is None:
        return _ok_or_502(await asyncio.to_thread(client.set_nozzle_temp, body.celsius))
    _require_capability(client, "multi_nozzle", "a per-tool nozzle setpoint")
    return _ok_or_502(await asyncio.to_thread(client.set_nozzle_temp, body.celsius, body.tool))


@router.post(
    "/{printer_id}/tool",
    summary="Select the active tool",
    response_model=OkOut,
    responses=_CONSOLE_RESPONSES,
    dependencies=[Depends(require_scope("printers:control"))],
)
async def select_tool(printer_id: PrinterId, body: ToolBody, session: AsyncSession = Depends(get_session)) -> dict:
    """Make a tool of a multi-tool printer the active one (needs the `tool_select` capability). Refused while printing."""
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "tool_select", "tool selection")
    _require_not_printing(client)
    return _ok_or_502(await asyncio.to_thread(client.select_tool, body.tool))


@router.post(
    "/{printer_id}/chamber-temp",
    summary="Set chamber temperature",
    response_model=OkOut,
    responses=_CONSOLE_RESPONSES,
    dependencies=[Depends(require_scope("printers:control"))],
)
async def set_chamber_temp(printer_id: PrinterId, body: ChamberTempBody, session: AsyncSession = Depends(get_session)) -> dict:
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "chamber_temp", "a chamber setpoint")
    return _ok_or_502(await asyncio.to_thread(client.set_chamber_temp, body.celsius))


@router.post(
    "/{printer_id}/resume-hold",
    summary="Resume a printer Themis put on hold",
    response_model=OkOut,
    responses={404: {"description": "Printer not found"}},
    dependencies=[Depends(require_scope("printers:control"))],
)
async def resume_hold(printer_id: PrinterId, session: AsyncSession = Depends(get_session)) -> dict:
    """BIZ-414: end the hold Themis placed (a print it didn't send, an alarm, a halted print, a lost connection) so the printer
    takes queue work again. A maintenance hold is not ended here: mark the item done or snooze it. An external-use hold leaves
    the plate gate as it is (still confirm the plate is clear). Idempotent: `ok` is true whether or not a hold was ended."""
    await _get_or_404(printer_id, session)
    if await printer_holds.release(session, printer_id):
        await session.commit()
        _printers.queue_engine.wake()
    return {"ok": True}


@router.get(
    "/{printer_id}/dispatch",
    summary="Why a printer is or isn't taking queue work",
    response_model=PrinterDispatchOut,
    responses={404: {"description": "Printer not found"}},
    dependencies=[Depends(require_scope("printers:read"))],
)
async def get_printer_dispatch(printer_id: PrinterId, session: AsyncSession = Depends(get_session)) -> dict:
    """BIZ-411: whether the printer takes queue work now (or the first reason it doesn't), the job it would claim next, and a
    verdict for each queued job targeting it (first 50 in queue order) — from the same rules the queue dispatches by."""
    from ...services import dispatch_explainer
    return await dispatch_explainer.explain_printer(_printers.queue_engine, session, await _get_or_404(printer_id, session))
