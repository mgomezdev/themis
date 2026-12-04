"""Map a value that entered Themis from outside (a plugin, a provider, an old row) into a closed set, never crashing on a stranger.

An unknown value is replaced by the documented default and logged ONCE per (field, value) per process, so a plugin that reports a bad
value on every poll cannot flood the log. Used for cosmetic or advisory strings (alarm severity, a plugin's nav placement, a slicing
provider's nozzle flow): never for a value whose absence should stop the work."""
from __future__ import annotations

import logging
from typing import Iterable

logger = logging.getLogger("app")

_warned: set[tuple[str, str]] = set()
_MAX_REMEMBERED = 512


def coerce_closed(value: object, allowed: Iterable[str], default: str, *, what: str) -> str:
    """`value` if it is one of `allowed`, else `default` (with a one-time warning naming `what` and the offending value)."""
    allowed = tuple(allowed)
    if isinstance(value, str) and value in allowed:
        return value
    key = (what, repr(value))
    if key not in _warned and len(_warned) < _MAX_REMEMBERED:
        _warned.add(key)
        logger.warning("Unknown %s %r (expected one of %s); using %r", what, value, ", ".join(allowed), default)
    return default
