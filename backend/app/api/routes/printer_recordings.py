"""Recordings a printer stored itself (timelapses): list, stream (inline playback with byte ranges), download, thumbnail, delete.

How a printer lists and serves them is its plugin's business (AbstractPrinterClient.list_recordings / open_recording /
open_recording_thumbnail / delete_recording); this module only proxies. A recording id is the plugin's opaque handle, passed back
verbatim — core never parses it or turns it into a URL.

Part of the `printers` routes: registered on the same `router` and imported at the bottom of printers.py; what tests replace on
that module is read as `_printers.<name>` at call time.
"""
from __future__ import annotations

import asyncio
import re
import threading
import urllib.parse
from collections.abc import AsyncIterator
from typing import Any

from fastapi import Depends, Header, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask
from starlette.concurrency import iterate_in_threadpool

from ...auth import require_scope
from ...database import get_session
from ...ids import PrinterId
from ...models import Printer
from ...services.abstract_printer_client import (
    AbstractPrinterClient, PrinterRecording, RangeNotSatisfiable, RecordingStream, RecordingUnavailable,
)
from ..schemas.printer_controls import OkOut
from ..schemas.recordings import AllPrinterRecordingsOut, PrinterRecordingsEntry
from . import printers as _printers
from .printer_controls import _ok_or_502, _require_capability
from .printers import _get_or_404, router

_LIST_TIMEOUT_S = 45            # SDCP history is one round trip per 20 prints; a large history takes a while
_THUMB_TYPES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})
_DELETE_TIMEOUT_S = 120         # a delete may take several printer calls (Moonraker: video, listing, previews)
_OPEN_TIMEOUT_S = 30            # until the printer starts answering; the stream itself is not time-limited
_RANGE = re.compile(r"^bytes=(\d+-\d*|-0*[1-9]\d*)$")        # a single range; anything else is ignored and the whole file served

RecordingIdQuery = Query(..., min_length=1, max_length=1024, description="A recording `id` from the listing, verbatim")

_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"description": "Printer or recording not found"},
    409: {"description": "Not supported by this printer, or the recording isn't ready (still being generated / failed)"},
    422: {"description": "Invalid recording id"},
    502: {"description": "The printer could not be read"},
    503: {"description": "Printer not connected"},
}


def _recording_dict(r: PrinterRecording) -> dict:
    return {"id": r.id, "name": r.name, "size": r.size, "created_at": r.created_at,
            "status": r.status if r.status in ("ready", "processing", "failed") else "failed",
            "has_thumbnail": r.has_thumbnail, "print_name": r.print_name, "print_seconds": r.print_seconds}


async def _list(client: AbstractPrinterClient) -> list[dict]:
    recs = await asyncio.wait_for(asyncio.to_thread(client.list_recordings), _LIST_TIMEOUT_S)
    return [_recording_dict(r) for r in recs]


async def _entry(printer: Printer, client: AbstractPrinterClient) -> dict:
    caps = client.get_capabilities()
    entry: dict[str, Any] = {"printer_id": printer.id, "printer_name": printer.name, "recordings": [], "error": None,
                             "unavailable": None, "can_delete": bool(caps.recording_delete)}
    try:
        entry["recordings"] = await _list(client)
    except RecordingUnavailable as e:
        entry["unavailable"] = str(e)
    except asyncio.TimeoutError:
        entry["error"] = "Timed out listing recordings"
    except Exception as e:                       # refused, 4xx/5xx, no answer to a protocol request…
        entry["error"] = f"Could not list recordings: {e}"
    return entry


@router.get(
    "/recordings/all",
    summary="Recordings stored on every printer",
    response_model=AllPrinterRecordingsOut,
    dependencies=[Depends(require_scope("printers:read"))],
)
async def list_all_printer_recordings(session: AsyncSession = Depends(get_session)) -> dict:
    """Every printer whose plugin serves recordings, listed concurrently. A printer that is offline, times out or has no
    recording storage reports `error` / `unavailable` instead of failing the request."""
    printers = (await session.execute(select(Printer).order_by(Printer.id))).scalars().all()

    async def one(p: Printer) -> dict | None:
        try:
            client = _printers.printer_manager.get_client(p.id)
        except (KeyError, ValueError):
            return None                          # dormant plugin / no client yet: can't tell whether it has recordings
        if not client.get_capabilities().recordings:
            return None
        if not client.connected:
            return {"printer_id": p.id, "printer_name": p.name, "recordings": [], "unavailable": None, "can_delete": False,
                    "error": "Printer not connected"}
        return await _entry(p, client)

    return {"printers": [e for e in await asyncio.gather(*(one(p) for p in printers)) if e is not None]}


@router.get(
    "/{printer_id}/recordings",
    summary="List a printer's recordings",
    response_model=PrinterRecordingsEntry,
    responses=_RESPONSES,
    dependencies=[Depends(require_scope("printers:read"))],
)
async def list_printer_recordings(printer_id: PrinterId, session: AsyncSession = Depends(get_session)) -> dict:
    """The recordings (timelapses) a printer holds, newest first."""
    printer = await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "recordings", "recordings")
    return await _entry(printer, client)


def _content_disposition(kind: str, filename: str) -> str:
    """RFC 6266: an ASCII fallback plus the exact UTF-8 name."""
    fallback = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in filename) or "recording"
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{urllib.parse.quote(filename, safe='')}"


def _abandonable(opener: Any, *args: Any) -> tuple[Any, Any]:
    """`opener(*args)` for a worker thread, plus `abandon()` for when the caller stops waiting: a stream that arrives after
    that is closed (wait_for cancels the wait, not the thread, and an unclosed stream holds a socket on the printer)."""
    lock = threading.Lock()
    state: dict[str, Any] = {"abandoned": False, "result": None}

    def run() -> Any:
        result = opener(*args)
        with lock:
            if state["abandoned"]:
                if result is not None:
                    result.close()
                return None
            state["result"] = result
        return result

    def abandon() -> None:
        with lock:
            state["abandoned"] = True
            late, state["result"] = state["result"], None
        if late is not None:
            late.close()

    return run, abandon


async def _open(client: AbstractPrinterClient, opener: Any, *args: Any) -> RecordingStream:
    run, abandon = _abandonable(opener, *args)
    try:
        stream = await asyncio.wait_for(asyncio.to_thread(run), _OPEN_TIMEOUT_S)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except RecordingUnavailable as e:
        raise HTTPException(409, str(e))
    except RangeNotSatisfiable as e:
        raise HTTPException(416, "Requested range not satisfiable",
                            headers={"Content-Range": f"bytes */{e.size}"} if e.size is not None else None)
    except (asyncio.TimeoutError, asyncio.CancelledError) as e:
        abandon()
        if isinstance(e, asyncio.CancelledError):
            raise
        raise HTTPException(502, "The printer did not answer in time")
    except Exception as e:
        raise HTTPException(502, f"Could not read the recording from the printer: {e}")
    if stream is None:
        raise HTTPException(404, "No such recording on this printer")
    return stream


def _respond(stream: RecordingStream, disposition: str | None, cache: str, media_type: str) -> StreamingResponse:
    if stream.status_code == 206 and not stream.content_range:
        stream.close()
        raise HTTPException(502, "The printer sent a partial answer without saying which part")
    # The bytes come from the printer but are served from Themis's origin: never let them run as a page.
    headers = {"Cache-Control": cache, "X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": "default-src 'none'; media-src 'self'; img-src 'self'; sandbox"}
    if stream.content_length is not None:
        headers["Content-Length"] = str(stream.content_length)
    if stream.status_code == 206:
        headers["Content-Range"] = stream.content_range or ""   # never empty: a 206 without it was refused above
    if stream.accept_ranges:
        headers["Accept-Ranges"] = "bytes"
    if disposition:
        headers["Content-Disposition"] = disposition

    async def body() -> AsyncIterator[bytes]:
        try:
            async for chunk in iterate_in_threadpool(stream.chunks):
                yield chunk
        finally:
            stream.close()                       # also when the browser leaves mid-video (seek, close the player)

    return StreamingResponse(body(), status_code=206 if stream.status_code == 206 else 200, media_type=media_type,
                             headers=headers, background=BackgroundTask(stream.close))   # closes even if body() never started


@router.get(
    "/{printer_id}/recordings/content",
    summary="Stream or download a recording",
    responses={**_RESPONSES, 206: {"description": "The requested byte range"},
               416: {"description": "Requested range not satisfiable"}},
    response_class=Response,
    dependencies=[Depends(require_scope("printers:read"))],
)
async def recording_content(
    printer_id: PrinterId,
    recording_id: str = RecordingIdQuery,
    download: bool = Query(False, description="Serve as an attachment (save) instead of inline (play)"),
    range_header: str | None = Header(None, alias="Range"),
    session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    """The recording's video, streamed from the printer as it arrives. A single `Range: bytes=…` is passed to the printer so a
    browser can seek (206 + Content-Range when the printer honours it, the whole file otherwise)."""
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "recordings", "recordings")
    byte_range = range_header.strip() if range_header and _RANGE.match(range_header.strip()) else None
    stream = await _open(client, client.open_recording, recording_id, byte_range)
    name = stream.filename or "recording"
    video = stream.content_type.lower().startswith("video/")
    kind = "inline" if video and not download else "attachment"           # anything that isn't video is only ever saved
    return _respond(stream, _content_disposition(kind, name), "private, max-age=300",
                    stream.content_type if video else "application/octet-stream")


@router.get(
    "/{printer_id}/recordings/thumbnail",
    summary="A recording's thumbnail image",
    responses=_RESPONSES,
    response_class=Response,
    dependencies=[Depends(require_scope("printers:read"))],
)
async def recording_thumbnail(
    printer_id: PrinterId, recording_id: str = RecordingIdQuery, session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    """A still for the recording (404 when the printer has none)."""
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "recordings", "recordings")
    stream = await _open(client, client.open_recording_thumbnail, recording_id)
    ctype = stream.content_type.lower()
    if ctype not in _THUMB_TYPES:                                        # raster only: an SVG can carry script
        stream.close()
        raise HTTPException(502, "The printer's thumbnail is not an image")
    return _respond(stream, None, "private, max-age=3600", ctype)


@router.delete(
    "/{printer_id}/recordings",
    summary="Delete a recording from the printer",
    response_model=OkOut,
    responses=_RESPONSES,
    dependencies=[Depends(require_scope("printers:control"))],
)
async def delete_recording(
    printer_id: PrinterId, recording_id: str = RecordingIdQuery, session: AsyncSession = Depends(get_session),
) -> dict:
    """Permanently remove a recording from the printer's storage (only where its plugin supports it)."""
    await _get_or_404(printer_id, session)
    client = _printers._get_connected_client(printer_id)
    _require_capability(client, "recording_delete", "deleting recordings")
    try:
        ok = await asyncio.wait_for(asyncio.to_thread(client.delete_recording, recording_id), _DELETE_TIMEOUT_S)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except RecordingUnavailable as e:
        raise HTTPException(409, str(e))
    except asyncio.TimeoutError:
        raise HTTPException(502, "The printer did not answer in time")
    except Exception as e:
        raise HTTPException(502, f"Could not delete the recording: {e}")
    return _ok_or_502(ok)
