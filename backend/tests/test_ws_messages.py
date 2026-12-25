"""The `/ws` frames (`app/api/schemas/ws.py`): every payload a producer sends fits its model, the frame that reaches the socket is
the producer's own bytes (never reordered, coerced or trimmed), and a producer that drifts from its model fails here."""
from __future__ import annotations

import ast
import json
import logging
from pathlib import Path
from typing import Any, get_args
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.schemas import ws as ws_module
from app.api.schemas.ws import WS_MESSAGE_ADAPTER, WsMessage
from app.api.websocket import EVENT_SCOPE_MAP, ConnectionManager
from app.plugins.bambu.client import PrinterState, serialize_bambu
from app.services.abstract_printer_client import PrinterCapabilities
from app.services.printer_manager import PrinterManager
from app.services.queue_engine import QueueEngine

APP_DIR = Path(__file__).resolve().parent.parent / "app"
MODEL_EVENT_TYPES = {
    get_args(m.model_fields["type"].annotation)[0] for m in get_args(get_args(WsMessage)[0])
}
ALL_SCOPES = ["fleet:read", "jobs:read", "queue:read"]


@pytest.fixture(autouse=True)
def _fresh_drift_log() -> None:
    ws_module._reported.clear()


class _Recorder:
    def __init__(self) -> None:
        self.frames: list[tuple[str, Any]] = []

    async def __call__(self, event: str, payload: Any) -> None:
        self.frames.append((event, payload))


def _wire(event: str, data: Any) -> str:
    return json.dumps({"type": event, "data": data})


def _fits_model(event: str, data: Any) -> None:
    """Strictly (no coercion), the way `checked_frame` checks it; raises on drift."""
    WS_MESSAGE_ADAPTER.validate_json(_wire(event, data), strict=True)


async def _sent(event: str, data: Any) -> str:
    """What a connected socket actually receives from `ConnectionManager.broadcast(event, data)`, as JSON text."""
    mgr = ConnectionManager()
    ws = AsyncMock()
    mgr.active_connections.append((ws, ALL_SCOPES))
    await mgr.broadcast(event, data)
    ws.send_json.assert_called_once()
    return json.dumps(ws.send_json.call_args[0][0])


async def test_job_and_queue_frames_from_the_queue_engine_fit_their_models_and_go_out_as_built(create_job, session_factory):
    rec = _Recorder()
    job_id = await create_job()
    engine = QueueEngine(session_factory, PrinterManager(), MagicMock(), broadcast_cb=rec)
    try:
        await engine._broadcast_job(job_id)
    finally:
        engine._executor.shutdown(wait=False)

    assert [e for e, _ in rec.frames] == ["job_update", "queue_update"]
    (_, job_update), (_, queue_update) = rec.frames
    assert list(job_update) == ["id", "status", "assigned_printer_id", "queue_position", "project_id", "waiting_reason"]
    for event, data in rec.frames:
        _fits_model(event, data)
        assert await _sent(event, data) == _wire(event, data)
    # the exact text a socket receives for a job update
    assert await _sent("job_update", job_update) == (
        f'{{"type": "job_update", "data": {{"id": {job_id}, "status": "queued", "assigned_printer_id": null, '
        f'"queue_position": {job_update["queue_position"]}, "project_id": null, "waiting_reason": null}}}}')


async def test_printer_state_frame_from_the_manager_fits_its_model_and_goes_out_as_built():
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
    _fits_model(event, data)
    assert await _sent(event, data) == _wire(event, data)


@pytest.mark.parametrize("event, data", [
    ("plate_clear_required", {"printer_id": 3}),
    ("printer_configured", {"printer_id": 3, "configured": True, "config_error": None}),
    ("printer_configured", {"printer_id": 3, "configured": False, "config_error": "no route to host"}),
    ("printer_topology", {"printer_id": 3, "topology": {"positions": []}, "revision": 2}),
    ("printer_topology", {"printer_id": 3, "error": "Refresh failed", "revision": 2}),
    ("alarms_changed", {"printer_id": 3}),
    ("alarms_changed", {"printer_id": None}),        # acknowledge-all spans every printer
    ("job_updated", {"job_id": 9}),
], ids=lambda v: v if isinstance(v, str) else "")
async def test_the_remaining_frames_fit_their_models_and_go_out_as_built(event, data):
    _fits_model(event, data)
    assert await _sent(event, data) == _wire(event, data)


async def test_key_order_is_the_producers_not_the_models(caplog):
    data = {"project_id": None, "queue_position": 1, "assigned_printer_id": None, "status": "queued", "id": 5}   # model order reversed
    with caplog.at_level(logging.WARNING, logger="app.websocket"):
        text = await _sent("job_update", data)
    assert text == _wire("job_update", data)
    assert text.index('"project_id"') < text.index('"id"')
    assert caplog.text == ""                                   # a reordered frame is not drift


@pytest.mark.parametrize("event, data", [
    ("job_updated", {"job_id": "7"}),                                                       # a coerced id
    ("alarms_changed", {"printer_id": "7"}),
    ("job_update", {"id": 1, "status": "queued", "assigned_printer_id": None, "queue_position": 1, "project_id": None, "new": 1}),
    ("job_update", {"id": 1, "status": "queued", "assigned_printer_id": None, "queue_position": 1}),       # a dropped key
    ("job_update", {"id": 1, "status": "nonsense", "assigned_printer_id": None, "queue_position": 1, "project_id": None}),
    ("printer_configured", {"printer_id": 3, "configured": 1, "config_error": None}),       # an int for a bool
    ("queue_update", [{"id": 1, "status": "queued", "queue_position": 1, "extra": 2}]),
    ("printer_state", {"state": "IDLE"}),                                                    # no id
    ("not_modelled", {"x": 1}),
])
async def test_a_payload_that_drifts_is_logged_and_still_sent_unchanged(event, data, caplog):
    with pytest.raises(ValueError):                             # pydantic's ValidationError is a ValueError
        _fits_model(event, data)
    with caplog.at_level(logging.WARNING, logger="app.websocket"):
        text = await _sent(event, data)
    assert text == _wire(event, data)                           # never coerced, trimmed, reordered or dropped
    (record,) = caplog.records
    assert record.levelno == logging.WARNING and record.exc_info is None
    assert "does not match its WsMessage model" in record.getMessage()


async def test_a_repeating_drift_is_logged_once_per_event_and_shape(caplog):
    stray = {"job_id": 1, "stray": True}
    with caplog.at_level(logging.WARNING, logger="app.websocket"):
        for _ in range(50):
            await _sent("job_updated", stray)
        assert len(caplog.records) == 1
        await _sent("job_updated", {"job_id": "1"})            # another shape of the same event
        assert len(caplog.records) == 2
        await _sent("alarms_changed", {"printer_id": 1, "stray": True})   # the same problem on another event
        assert len(caplog.records) == 3
        await _sent("job_updated", stray)
        assert len(caplog.records) == 3


def _broadcast_event_literals() -> set[str]:
    """Every event name passed as the first argument of a call to anything named `*broadcast*` (including aliases such as
    `broadcast("alarms_changed", ...)` and `_on_state_broadcast`, `_broadcast_cb`)."""
    found: set[str] = set()
    for path in APP_DIR.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            first = node.args[0]
            if "broadcast" in name and isinstance(first, ast.Constant) and isinstance(first.value, str):
                found.add(first.value)
    return found


def test_every_event_the_backend_broadcasts_has_a_model_and_a_scope():
    """A new `broadcast("x", ...)` without a model in schemas/ws.py (and a scope in `EVENT_SCOPE_MAP`) fails here."""
    sent = _broadcast_event_literals()
    assert sent >= {"printer_state", "job_update", "queue_update", "printer_topology", "alarms_changed"}   # the scan finds the producers
    assert sent <= MODEL_EVENT_TYPES, f"events without a WsMessage model: {sorted(sent - MODEL_EVENT_TYPES)}"
    assert MODEL_EVENT_TYPES <= set(EVENT_SCOPE_MAP), f"events with no scope: {sorted(MODEL_EVENT_TYPES - set(EVENT_SCOPE_MAP))}"
    assert set(EVENT_SCOPE_MAP) <= MODEL_EVENT_TYPES


async def test_a_connection_without_the_scope_does_not_get_the_frame():
    mgr = ConnectionManager()
    ws = AsyncMock()
    mgr.active_connections.append((ws, ["jobs:read", "queue:read"]))
    await mgr.broadcast("alarms_changed", {"printer_id": 1})
    await mgr.broadcast("printer_topology", {"printer_id": 1, "error": "Refresh failed", "revision": 1})
    ws.send_json.assert_not_called()


async def test_openapi_carries_the_frame_models(client):
    spec = (await client.get("/openapi.json")).json()
    schemas = spec["components"]["schemas"]
    assert set(schemas["WsMessage"]["discriminator"]["mapping"]) == MODEL_EVENT_TYPES
    assert schemas["WsJobUpdate"]["properties"]["id"]["x-id-kind"] == "job"
    assert schemas["WsPrinterConfigured"]["properties"]["printer_id"]["x-id-kind"] == "printer"
    assert {"type": "null"} in schemas["WsAlarmsChanged"]["properties"]["printer_id"]["anyOf"]


def test_a_schema_name_clash_in_openapi_is_an_error():
    from fastapi import FastAPI
    from pydantic import BaseModel

    from app.api.ws_openapi import install_ws_schemas

    class WsJobRef(BaseModel):          # same name as a /ws model, different shape
        other: str

    app = FastAPI()

    @app.get("/x", response_model=WsJobRef)
    def x() -> WsJobRef:
        return WsJobRef(other="a")

    install_ws_schemas(app)
    with pytest.raises(RuntimeError, match="WsJobRef"):
        app.openapi()
