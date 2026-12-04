"""Frames the live `/ws` feed sends (`api/websocket.py` `ConnectionManager.broadcast`): `{"type": <event>, "data": <payload>}`.

One model per event, joined into the `WsMessage` union discriminated on `type`. `ConnectionManager.broadcast` builds every
payload through `ws_payload`, so a producer that drifts from its model is logged (and the frame still goes out unchanged).
The union is not served by a route: `ws_openapi.add_ws_schemas` adds it to `openapi.json` so `npm run gen:api` types the
frontend's `/ws` readers from it. Field order is the key order on the wire (the dump keeps the producer's order)."""
from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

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
    awaiting_plate_clear: bool | None = None


class WsPrinterRef(_Closed):
    printer_id: PrinterId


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
    data: WsPrinterRef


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


def ws_payload(event_type: str, data: Any) -> dict[str, Any]:
    """The frame to send for `event_type`, built through its model. An event with no model, or data that no longer fits its model,
    is logged and sent as given (the feed never drops a frame over a schema drift; the tests catch the drift)."""
    frame = {"type": event_type, "data": data}
    try:
        message = WS_MESSAGE_ADAPTER.validate_python(frame)
    except Exception:  # noqa: BLE001 - a frame with no/another shape still goes out
        logger.exception("ws frame %r does not match its WsMessage model", event_type)
        return frame
    if event_type == "printer_state":
        return frame        # open telemetry: vendor keys keep the order the client built them in
    dumped: dict[str, Any] = message.model_dump(mode="json", exclude_unset=True)
    return dumped
