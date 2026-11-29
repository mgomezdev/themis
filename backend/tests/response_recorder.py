"""Opt-in recorder of every `client` response, for the response-model parity check (type-safety track R).

Off unless `THEMIS_RECORD_RESPONSES=<dir>` is set (then `recording_hooks` returns nothing and the fixture is untouched). When on, each
response the `client` fixture receives is appended to `<dir>/<xdist worker>.jsonl` as
`{test, method, route, url, status, body}`: `route` is the matched path template, `body` the parsed JSON (non-JSON bodies are recorded as
`{"<non-json>": content-type}`). Volatile values are masked so two runs of the same code record identical files, yet a *format* change
still shows: test IPs, UUIDs and API keys become `<ip>`/`<uuid>`/`<api-key>`, ISO datetimes keep their zone suffix (`<datetime Z>` vs `<datetime +00:00>`), and `golden.mask` blanks the keys in
`VOLATILE_KEYS`. `scripts/response_parity.py` diffs two recordings."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from starlette.routing import Match

from tests.golden import mask

ENV_VAR = "THEMIS_RECORD_RESPONSES"
VOLATILE_KEYS = {"api_key", "raw_key", "secret", "token", "access_token"}
_TEST_IP = re.compile(r"198\.51\.\d+\.\d+")     # tests/printer_ips.py hands these out from a counter shared by whatever the worker ran before
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b|\b[0-9a-f]{32}\b")   # random per run
_PATH_TOKEN = re.compile(r"(?<=/)[A-Za-z0-9_-]{43}(?=$|[/?])")   # share-link tokens (secrets.token_urlsafe(32)) in a path
_API_KEY = re.compile(r"\bthm_[\w-]+")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(Z|[+-]\d{2}:\d{2})?$")


def mask_text(text: str) -> str:
    return _API_KEY.sub("<api-key>", _UUID.sub("<uuid>", _TEST_IP.sub("<ip>", text)))


def normalise(value):
    """Mask volatile keys, and replace each ISO datetime string by a placeholder that keeps its zone suffix."""
    value = mask(value, VOLATILE_KEYS)
    if isinstance(value, dict):
        return {k: normalise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalise(v) for v in value]
    if isinstance(value, str):
        if m := _ISO.match(value):
            return f"<datetime {m.group(1) or 'naive'}>"
        return mask_text(value)
    return value


def effective_routes(app) -> list:
    """The app's HTTP routes with their full path (prefixes applied). FastAPI >= 0.16x keeps included routers as lazy wrappers
    (`app.routes` holds `_IncludedRouter`s); their `effective_route_contexts()` are the real routes, with `path`, `methods`,
    `response_model`, `status_code` and `endpoint`."""
    out = []
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        out.extend(contexts() if contexts is not None else [route])
    # API routes only: with a built frontend (`frontend/dist`), `register_spa` adds a catch-all `GET /{full_path:path}` that
    # serves static files; it is not part of the API contract and would match every unknown path.
    return [r for r in out if getattr(r, "methods", None) and hasattr(r, "endpoint") and r.path.startswith("/api")]


def route_template(app, method: str, path: str) -> str:
    scope = {"type": "http", "method": method, "path": path, "root_path": ""}
    for route in effective_routes(app):
        match, _ = route.matches(scope) if hasattr(route, "matches") else (Match.NONE, None)
        if match == Match.FULL:
            return route.path
    return path


def recording_hooks(app, test_id: str) -> dict:
    """`event_hooks` for the test client; empty when recording is off."""
    out_dir = os.environ.get(ENV_VAR)
    if not out_dir:
        return {}
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    out_file = target / f"{os.environ.get('PYTEST_XDIST_WORKER', 'main')}.jsonl"

    async def record(response) -> None:
        if response.headers.get("content-type", "").startswith(("text/event-stream", "multipart/x-mixed-replace")):
            return                                  # an endless stream: reading it would hang the test
        await response.aread()
        request = response.request
        try:
            body = normalise(response.json())
        except ValueError:
            body = {"<non-json>": response.headers.get("content-type", "")}
        row = {
            "test": test_id, "method": request.method, "route": route_template(app, request.method, request.url.path),
            "url": _PATH_TOKEN.sub("<token>", mask_text(request.url.raw_path.decode())), "status": response.status_code, "body": body,
        }
        with out_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")

    return {"response": [record]}
