"""Frames the live `/ws` feed sends (`api/websocket.py` `ConnectionManager.broadcast`): `{"type": <event>, "data": <payload>}`.

One model per event, joined into the `WsMessage` union discriminated on `type`. `ConnectionManager.broadcast` builds every
payload through `checked_frame`: it validates the producer's frame and always sends it unchanged (key order, values and
all), so a producer that drifts from its model is logged once, never altered. The union is not served by a route:
`ws_openapi.install_ws_schemas` adds it to `openapi.json` so `npm run gen:api` types the frontend's `/ws` readers from it."""
from __future__ import annotations

import json
import logging
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from ...enums import JobStatus
from ...ids import JobId, PrinterId, ProjectId
from .common import JsonObject, Number

logger = logging.getLogger("app.websocket")


class _Closed(BaseModel):
    """A payload with a fixed key set: an extra key is drift (it would be stripped from the frame), so validation rejects it."""
    model_config = ConfigDict(extra="forbid")


class WsPrinterState(BaseModel):
    """A printer's live telemetry (the client's normalized state): only `id` is guaranteed. A vendor adds keys of its own, which
    pass through. The frontend merges it into the fleet row it already holds."""
    model_config = ConfigDict(extra="allow")
    id: PrinterId
    printer_type: str | None = None
    connected: bool | None = None
    state: str | None = None
    progress: Number | None = None
    remaining_time: Number | None = None
    layer_num: Number | None = None
    total_layers: Number | None = None
    temperatures: JsonObject | None = None
    capabilities: dict[str, bool] | None = None
    current_print: str | None = None
    fan_model: Number | None = None
    fan_aux: Number | None = None
    fan_box: Number | None = None
    speed_factor: Number | None = None
    klippy_state: str | None = None
    cover_url: str | None = None
    active_tool: int | None = None    # 0-based active tool of a multi-tool printer, when the plugin reports it
    awaiting_plate_clear: bool | None = None
    idle: bool | None = None    # connected and the client's own is_idle (plate-cleared refuses a connected printer that is not idle)
    status_reason: str | None = None   # why it is paused or in error, in the printer's words


class WsPrinterRef(_Closed):
    printer_id: PrinterId


class WsAlarmsChanged(_Closed):
    """`printer_id` is null when the change spans every printer (acknowledge all)."""
    printer_id: PrinterId | None


class WsPrinterConfigured(_Closed):
    printer_id: PrinterId
    configured: bool
    config_error: str | None


class WsPrinterTopology(_Closed):
    """A topology refresh finished: `topology` + `revision` on success, `error` + `revision` when it failed."""
    printer_id: PrinterId
    topology: JsonValue = None
    error: str | None = None
    revision: int


class WsJobRef(_Closed):
    job_id: JobId


class WsJobUpdate(_Closed):
    id: JobId
    status: JobStatus
    assigned_printer_id: PrinterId | None
    queue_position: Number | None
    project_id: ProjectId | None
    waiting_reason: str | None = None   # why a `sliced` job isn't starting (as in `GET /queue`)


class WsQueueEntry(_Closed):
    id: JobId
    status: JobStatus
    queue_position: Number | None


class WsPrinterStateMessage(_Closed):
    type: Literal["printer_state"]
    data: WsPrinterState


class WsPlateClearRequiredMessage(_Closed):
    type: Literal["plate_clear_required"]
    data: WsPrinterRef


class WsPrinterConfiguredMessage(_Closed):
    type: Literal["printer_configured"]
    data: WsPrinterConfigured


class WsPrinterTopologyMessage(_Closed):
    type: Literal["printer_topology"]
    data: WsPrinterTopology


class WsAlarmsChangedMessage(_Closed):
    type: Literal["alarms_changed"]
    data: WsAlarmsChanged


class WsJobUpdatedMessage(_Closed):
    type: Literal["job_updated"]
    data: WsJobRef


class WsJobUpdateMessage(_Closed):
    type: Literal["job_update"]
    data: WsJobUpdate


class WsQueueUpdateMessage(_Closed):
    type: Literal["queue_update"]
    data: list[WsQueueEntry]


WsMessage = Annotated[
    WsPrinterStateMessage | WsPlateClearRequiredMessage | WsPrinterConfiguredMessage | WsPrinterTopologyMessage
    | WsAlarmsChangedMessage | WsJobUpdatedMessage | WsJobUpdateMessage | WsQueueUpdateMessage,
    Field(discriminator="type"),
]
WS_MESSAGE_ADAPTER: TypeAdapter[Any] = TypeAdapter(WsMessage)


_reported: set[tuple[str, tuple[tuple[str, str], ...]]] = set()


def checked_frame(event_type: str, data: Any) -> dict[str, Any]:
    """The frame for `event_type`, checked against its model and returned exactly as the producer built it.

    The check is strict (an int id sent as `"7"`, a missing or extra key and an unknown event all fail it). A frame that fails is
    never changed, trimmed or dropped: it is logged once per event type and shape at warning level and sent as given, so the
    feed keeps working and a repeating drift can't flood the log. The tests catch the drift."""
    frame: dict[str, Any] = {"type": event_type, "data": data}
    try:
        WS_MESSAGE_ADAPTER.validate_json(json.dumps(frame), strict=True)
    except ValidationError as exc:
        shape = tuple(sorted((".".join(str(part) for part in e["loc"]), e["type"]) for e in exc.errors()))
        if (event_type, shape) not in _reported:
            _reported.add((event_type, shape))
            logger.warning("ws frame %r does not match its WsMessage model: %s", event_type,
                           "; ".join(f"{loc or '-'} ({kind})" for loc, kind in shape))
    except (TypeError, ValueError):
        if (event_type, ()) not in _reported:
            _reported.add((event_type, ()))
            logger.warning("ws frame %r is not JSON serialisable", event_type)
    return frame
