"""Lenient, field-by-field decode of a printer's status payload (MQTT / WebSocket JSON) into pydantic models.

Policy (shared by every vendor plugin; vendor-neutral, names no vendor): a payload is parsed *before* anything reaches the
`AbstractPrinterClient` consumers. A field that fails validation is **dropped** — the decoded model and the returned cleaned dict
look exactly as if the printer had never sent it, so whatever the client already does for an absent field happens — and a
warning names the printer, the field path and a short repr of the bad value. One bad field never drops its siblings or blanks
the printer's state. A payload that is not a JSON object at all is dropped whole (with the same warning).

Warnings are throttled per (printer, field) by `PayloadWarnings`: the first occurrence logs, later ones within
`WARN_INTERVAL_S` are only counted, and the next one after the interval logs again with the suppressed count. A printer that
streams a bad field several times a second therefore costs one log line per interval, not a flood.

Models subclass `PayloadModel`. Use the `Py*` annotated types below where the client used to coerce with `float()` / `int()`,
so every input that coerced before still does (and to the same Python value); presence is read with `present()`, which tells
"sent" from "absent" like the old `"key" in payload` checks did."""
from __future__ import annotations

import copy
import logging
import threading
import time
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, ValidationError
from typing import Annotated

WARN_INTERVAL_S = 600.0     # per (printer, field): at most one warning per 10 minutes
_REPR_MAX = 60
_MAX_DROPS = 64             # a payload with more bad fields than this is a broken payload; stop retrying

M = TypeVar("M", bound="PayloadModel")


class PayloadModel(BaseModel):
    """Base for a decoded payload: unknown keys are ignored, every field has a default (absent is normal)."""
    model_config = ConfigDict(extra="ignore")


def present(model: BaseModel, name: str) -> bool:
    """The printer sent `name` (even as null) — the typed counterpart of `name in payload`."""
    return name in model.model_fields_set


def _to_float(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError(f"not coercible with float(): {e}") from None


def _to_int(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError(f"not coercible with int(): {e}") from None


def _number(v: Any) -> Any:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("expected a number")
    return v


def _scalar(v: Any) -> Any:
    if isinstance(v, (dict, list)):
        raise ValueError("expected a scalar")
    return v


PyFloat = Annotated[float, BeforeValidator(_to_float)]          # accepts exactly what `float(x)` accepts
PyInt = Annotated[int, BeforeValidator(_to_int)]                # accepts exactly what `int(x)` accepts
Number = Annotated[int | float, BeforeValidator(_number)]       # a JSON number, kept as sent (int stays int)
Scalar = Annotated[Any, BeforeValidator(_scalar)]               # any JSON scalar (str/number/bool/null), kept as sent


def _short(text: str) -> str:
    return text if len(text) <= _REPR_MAX else text[:_REPR_MAX] + "..."


class PayloadWarnings:
    """Throttled drop warnings, one instance per client. `clock` is injectable so tests never sleep."""

    def __init__(self, logger: logging.Logger, interval_s: float = WARN_INTERVAL_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._logger = logger
        self._interval = interval_s
        self.clock = clock
        self._lock = threading.Lock()
        self._seen: dict[tuple[str, str], list[float | int]] = {}   # (printer, field) -> [last logged at, suppressed since]

    def warn(self, printer: str, field: str, value: Any, reason: str) -> None:
        key = (printer, field)
        now = self.clock()
        with self._lock:
            entry = self._seen.get(key)
            if entry is not None and now - entry[0] < self._interval:
                entry[1] += 1
                return
            suppressed = int(entry[1]) if entry else 0
            self._seen[key] = [now, 0]
        text, reason = _short(repr(value)), _short(reason)
        extra = f" ({suppressed} similar suppressed since the last warning)" if suppressed else ""
        self._logger.warning("%s: dropped malformed payload field %s = %s (%s)%s", printer, field, text, reason, extra)


def _drop(data: Any, loc: tuple) -> tuple[bool, tuple]:
    """Delete the deepest existing element `loc` points at. Returns (removed, path actually removed)."""
    cur = data
    parent: Any = None
    key: Any = None
    path: list = []
    for comp in loc:
        if isinstance(cur, dict) and comp in cur:
            parent, key, cur = cur, comp, cur[comp]
        elif isinstance(cur, list) and isinstance(comp, int) and 0 <= comp < len(cur):
            parent, key, cur = cur, comp, cur[comp]
        else:
            break
        path.append(comp)
    if parent is None:
        return False, ()
    del parent[key]
    return True, tuple(path)


def decode_payload(model_cls: type[M], data: Any, *, printer: str, warnings: PayloadWarnings,
                   field: str = "<payload>", prefix: str = "",
                   drop_item_on: Callable[[tuple], bool] | None = None) -> tuple[M | None, dict]:
    """Decode `data` into `model_cls`, dropping (and warning about) every field that fails. Returns (model, cleaned):
    `cleaned` is `data` minus the dropped fields, for code that keeps the raw dict (topology, `raw` snapshots).
    A non-object payload returns (None, {}) after one warning. `prefix` is prepended to the field paths in warnings, for a
    sub-object decoded on its own (e.g. `extruder1.`). `drop_item_on(loc)` marks a field whose failure makes the whole list
    element it sits in unusable (an identifier): that element is removed, not just the field (the warning still names the field)."""
    if not isinstance(data, dict):
        warnings.warn(printer, field, data, "payload is not a JSON object")
        return None, {}
    try:
        return model_cls.model_validate(data), data       # the well-formed path: no copy, no extra work
    except ValidationError as err:
        errors = err.errors()
    cleaned = copy.deepcopy(data)
    for _ in range(_MAX_DROPS):
        first = errors[0]
        loc = tuple(first["loc"])
        value = _lookup(cleaned, loc)
        drop_loc = loc[:-1] if drop_item_on and len(loc) >= 2 and isinstance(loc[-2], int) and drop_item_on(loc) else loc
        removed, path = _drop(cleaned, drop_loc)
        if drop_loc is not loc:
            path = loc
        warnings.warn(printer, prefix + ".".join(str(c) for c in (path or loc)) or field, value, first["msg"])
        if not removed:
            return None, {}                                # cannot localise the error: treat the payload as unusable
        try:
            return model_cls.model_validate(cleaned), cleaned
        except ValidationError as again:
            errors = again.errors()
    return None, {}


def _lookup(data: Any, loc: tuple) -> Any:
    cur = data
    for comp in loc:
        if isinstance(cur, dict) and comp in cur:
            cur = cur[comp]
        elif isinstance(cur, list) and isinstance(comp, int) and 0 <= comp < len(cur):
            cur = cur[comp]
        else:
            break
    return cur
