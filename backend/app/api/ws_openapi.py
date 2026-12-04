"""Puts the `/ws` frame models (`schemas/ws.py`) into `openapi.json`.

A WebSocket route has no place in OpenAPI, so the `WsMessage` union and its models are added to `components.schemas` here; `npm run
gen:api` then types the frontend's `/ws` readers from them (`Schemas['WsMessage']`) instead of hand-written shapes."""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from .schemas.ws import WS_MESSAGE_ADAPTER


def install_ws_schemas(app: FastAPI) -> None:
    default_openapi = app.openapi

    def openapi() -> dict[str, Any]:
        spec = default_openapi()
        generated = WS_MESSAGE_ADAPTER.json_schema(ref_template="#/components/schemas/{model}", mode="validation")
        schemas: dict[str, Any] = spec.setdefault("components", {}).setdefault("schemas", {})
        for name, schema in generated.pop("$defs", {}).items():
            schemas.setdefault(name, schema)
        schemas["WsMessage"] = {"title": "WsMessage", "description": "A frame of the live /ws feed.", **generated}
        return spec

    app.openapi = openapi  # type: ignore[method-assign]
