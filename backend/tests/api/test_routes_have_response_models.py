"""Every HTTP route declares what it returns (type-safety track R): a `response_model`, or a 204 with no body.

`response_model_allowlist.txt` lists the routes not converted yet (or that can't have a model, with the reason). It only shrinks: a
route that gains a model must come off the list, and a listed route that no longer exists must too. Format, one per line:
`METHOD /path  # reason` (blank lines and `#` lines are comments)."""
from __future__ import annotations

import dataclasses
import types
import typing
from typing import Any
from pathlib import Path

from fastapi.routing import APIRoute
from pydantic import BaseModel

from app.main import app
from tests.response_recorder import effective_routes

ALLOWLIST = Path(__file__).with_name("response_model_allowlist.txt")


def _routes() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for route in effective_routes(app):
        if isinstance(getattr(route, "original_route", route), APIRoute):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                out[f"{method} {route.path}"] = route
    return out


_SCALARS = (str, int, float, bool)


def _is_typed(tp: object) -> bool:
    """A declared shape, not a bag: a model / TypedDict / dataclass / scalar, or a list/dict/union of those. FastAPI infers
    `response_model` from a `-> dict` or `-> list[dict]` return annotation, which declares nothing, so that does not count."""
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin in (typing.Union, types.UnionType):
        return all(_is_typed(a) for a in args if a is not type(None))
    if origin in (list, set, frozenset):
        return bool(args) and _is_typed(args[0])
    if origin is dict:
        return len(args) == 2 and _is_typed(args[1])
    if origin is typing.Annotated:
        return _is_typed(args[0])
    if isinstance(tp, type):
        return issubclass(tp, _SCALARS) or issubclass(tp, BaseModel) or typing.is_typeddict(tp) or dataclasses.is_dataclass(tp)
    return False


def _has_contract(route: Any) -> bool:
    return route.status_code == 204 or (route.response_model is not None and _is_typed(route.response_model))


def _allowlist() -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        text, _, reason = line.partition("#")
        if text.strip():
            key = " ".join(text.split())
            assert key not in entries, f"{key} is listed twice in {ALLOWLIST.name}"
            entries[key] = reason.strip()
    return entries


def test_every_route_has_a_response_model_or_is_allowlisted():
    allowed = _allowlist()
    missing = sorted(k for k, r in _routes().items() if not _has_contract(r) and k not in allowed)
    assert not missing, "Routes with no response_model (add one in app/api/schemas/, or allowlist with a reason):\n  " + "\n  ".join(missing)


def test_allowlist_only_shrinks():
    routes, allowed = _routes(), _allowlist()
    stale = sorted(k for k in allowed if k not in routes)
    converted = sorted(k for k in allowed if k in routes and _has_contract(routes[k]))
    assert not stale, "Allowlisted routes that no longer exist (remove them):\n  " + "\n  ".join(stale)
    assert not converted, "Allowlisted routes that now have a response_model (remove them):\n  " + "\n  ".join(converted)
    assert all(allowed.values()), "Every allowlist entry needs a `# reason`"
