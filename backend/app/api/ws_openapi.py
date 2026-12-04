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
        wanted = {**generated.pop("$defs", {}), "WsMessage": {"title": "WsMessage", "description": "A frame of the live /ws feed.", **generated}}
        for name, schema in wanted.items():
            # The spec is cached and this runs on every call: a repeat finds its own schema, a different one under the name is a clash.
            if schemas.setdefault(name, schema) != schema:
                raise RuntimeError(f"/ws schema {name!r} collides with a different schema of the same name in openapi.json")
        return spec

    app.openapi = openapi  # type: ignore[method-assign]
