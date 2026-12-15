"""Reconnect backoff shared by the long-lived printer transports (Elegoo SDCP, Moonraker)."""
from __future__ import annotations

import random
from collections.abc import Callable

RECONNECT_MIN = 1.0         # first retry after a drop; doubles per failed attempt ...
RECONNECT_MAX = 60.0        # ... up to this, with ±25 % jitter so a fleet does not reconnect in lockstep


def reconnect_delay(attempt: int, rand: Callable[[], float] = random.random) -> float:
    """Seconds to wait before reconnect attempt `attempt` (0 = the first retry after a drop): exponential, capped, ±25 % jitter."""
    base = min(RECONNECT_MAX, RECONNECT_MIN * (2 ** min(attempt, 16)))
    return base * (0.75 + 0.5 * rand())
