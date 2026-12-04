"""The `/ws` frames (`app/api/schemas/ws.py`): every payload a producer sends is built through its model, the wire format is the
one the producers always sent (byte for byte), and a producer that drifts from its model fails here."""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, get_args
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from app.api.schemas.ws import WS_MESSAGE_ADAPTER, WsMessage, ws_payload
from app.api.websocket import ConnectionManager
from app.plugins.bambu.client import PrinterState, serialize_bambu
from app.services.abstract_printer_client import PrinterCapabilities
from app.services.printer_manager import PrinterManager
from app.services.queue_engine import QueueEngine

APP_DIR = Path(__file__).resolve().parent.parent / "app"
MODEL_EVENT_TYPES = {
    get_args(m.model_fields["type"].annotation)[0] for m in get_args(get_args(WsMessage)[0])
}


class _Recorder:
    def __init__(self) -> None:
        self.frames: list[tuple[str, Any]] = []

    async def __call__(self, event: str, payload: Any) -> None:
        self.frames.append((event, payload))


def _wire(event: str, data: Any) -> str:
    return json.dumps({"type": event, "data": data})


def _assert_unchanged_on_the_wire(event: str, data: Any) -> None:
    """The model validates the producer's payload, and the frame that goes out is the producer's own bytes."""
    WS_MESSAGE_ADAPTER.validate_python({"type": event, "data": data})     # raises on drift
    assert json.dumps(ws_payload(event, data)) == _wire(event, data)


async def test_job_and_queue_frames_from_the_queue_engine_keep_the_wire_format(create_job, session_factory):
    rec = _Recorder()
    job_id = await create_job()
    engine = QueueEngine(session_factory, PrinterManager(), MagicMock(), broadcast_cb=rec)
    try:
        await engine._broadcast_job(job_id)
    finally:
        engine._executor.shutdown(wait=False)

    kinds = [e for e, _ in rec.frames]
    assert kinds == ["job_update", "queue_update"]
    (_, job_update), (_, queue_update) = rec.frames
    assert set(job_update) == {"id", "status", "assigned_printer_id", "queue_position", "project_id"}
    for event, data in rec.frames:
        _assert_unchanged_on_the_wire(event, data)
    # the exact frame, as the browser reads it
    assert _wire("job_update", job_update) == (
        f'{{"type": "job_update", "data": {{"id": {job_id}, "status": "queued", "assigned_printer_id": null, '
        f'"queue_position": {job_update["queue_position"]}, "project_id": null}}}}')
    assert json.dumps(ws_payload("queue_update", queue_update)) == _wire("queue_update", queue_update)


async def test_printer_state_frame_from_the_manager_keeps_the_wire_format():
    mgr = PrinterManager()
    client = MagicMock()
    client.printer_type = "bambu"
    client.connected = True
    client.get_capabilities.return_value = PrinterCapabilities()
    client.state = PrinterState(connected=True, state="IDLE", progress=42.5, temperatures={"nozzle": 210.0, "bed": 60.0})
    client.serialize_state.side_effect = lambda printer_id: serialize_bambu(client.state, printer_id)
    mgr._clients[1] = client
    rec = _Recorder()
    mgr.set_broadcast_callback(rec)

    await mgr.on_state_change(1, client.state)

    (event, data), = [f for f in rec.frames if f[0] == "printer_state"]
    assert data["id"] == 1 and data["state"] == "IDLE"
    _assert_unchanged_on_the_wire(event, data)


@pytest.mark.parametrize("event, data", [
    ("plate_clear_required", {"printer_id": 3}),
    ("printer_configured", {"printer_id": 3, "configured": True, "config_error": None}),
    ("printer_configured", {"printer_id": 3, "configured": False, "config_error": "no route to host"}),
    ("printer_topology", {"printer_id": 3, "topology": {"positions": []}, "revision": 2}),
    ("printer_topology", {"printer_id": 3, "error": "Refresh failed", "revision": 2}),
    ("alarms_changed", {"printer_id": 3}),
    ("job_updated", {"job_id": 9}),
], ids=lambda v: v if isinstance(v, str) else "")
def test_the_remaining_frames_keep_the_wire_format(event, data):
    _assert_unchanged_on_the_wire(event, data)


async def test_the_manager_sends_the_frames_it_builds_through_the_models():
    """A real broadcast: the socket receives exactly the model-built frame."""
    mgr = ConnectionManager()
    ws = AsyncMock()
    mgr.active_connections.append((ws, ["fleet:read", "queue:read", "jobs:read"]))
    await mgr.broadcast("printer_configured", {"printer_id": 3, "configured": True, "config_error": None})
    sent = ws.send_json.call_args[0][0]
    assert json.dumps(sent) == _wire("printer_configured", {"printer_id": 3, "configured": True, "config_error": None})


async def test_the_connection_manager_builds_every_frame_through_the_models(caplog):
    mgr = ConnectionManager()
    ws = AsyncMock()
    mgr.active_connections.append((ws, ["jobs:read"]))
    with caplog.at_level(logging.ERROR, logger="app.websocket"):
        await mgr.broadcast("job_updated", {"job_id": 1, "stray": True})
    assert "does not match its WsMessage model" in caplog.text
    ws.send_json.assert_called_once_with({"type": "job_updated", "data": {"job_id": 1, "stray": True}})


@pytest.mark.parametrize("event, data", [
    ("job_update", {"id": 1, "status": "queued", "assigned_printer_id": None, "queue_position": 1, "project_id": None, "new": 1}),
    ("job_update", {"id": 1, "status": "queued", "assigned_printer_id": None, "queue_position": 1}),       # a dropped key
    ("job_update", {"id": 1, "status": "nonsense", "assigned_printer_id": None, "queue_position": 1, "project_id": None}),
    ("printer_configured", {"printer_id": "3", "configured": True, "config_error": None, "extra": 1}),
    ("queue_update", [{"id": 1, "status": "queued", "queue_position": 1, "extra": 2}]),
    ("printer_state", {"state": "IDLE"}),                                                                    # no id
])
def test_a_payload_that_drifts_from_its_model_is_flagged_and_still_sent_unchanged(event, data, caplog):
    with pytest.raises(ValidationError):
        WS_MESSAGE_ADAPTER.validate_python({"type": event, "data": data})
    with caplog.at_level(logging.ERROR, logger="app.websocket"):
        frame = ws_payload(event, data)
    assert frame == {"type": event, "data": data}      # the feed never drops or trims a frame over drift
    assert "does not match its WsMessage model" in caplog.text


def test_every_event_the_backend_broadcasts_has_a_model():
    """A new `_on_state_broadcast("x", ...)` / `_broadcast_cb("x", ...)` without a model in schemas/ws.py fails here."""
    pattern = re.compile(r"""(?:_on_state_broadcast|_broadcast_cb|broadcast_callback)\(\s*["'](\w+)["']""")
    sent = {m for p in APP_DIR.rglob("*.py") for m in pattern.findall(p.read_text(encoding="utf-8"))}
    assert sent >= {"printer_state", "job_update", "queue_update", "printer_topology", "alarms_changed"}   # the scan finds the producers
    assert sent <= MODEL_EVENT_TYPES, f"events without a WsMessage model: {sorted(sent - MODEL_EVENT_TYPES)}"


async def test_openapi_carries_the_frame_models(client):
    spec = (await client.get("/openapi.json")).json()
    schemas = spec["components"]["schemas"]
    assert set(schemas["WsMessage"]["discriminator"]["mapping"]) == MODEL_EVENT_TYPES
    assert schemas["WsJobUpdate"]["properties"]["id"]["x-id-kind"] == "job"
    assert schemas["WsPrinterConfigured"]["properties"]["printer_id"]["x-id-kind"] == "printer"
