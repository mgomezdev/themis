"""Job start windows: `jobs.not_before`, and the HH:MM parsing shared by availability schedules and priority timeblocks."""
from __future__ import annotations

import re
from datetime import datetime, timezone

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def parse_hhmm(value: str) -> int:
    """'HH:MM' → minutes since midnight. Raises ValueError on anything else."""
    m = _HHMM.match(value or "")
    if not m:
        raise ValueError(f"{value!r} is not a 24h HH:MM time")
    return int(m.group(1)) * 60 + int(m.group(2))


def parse_not_before(value: str) -> str:
    """Normalise a client timestamp to a UTC ISO string. A value with no offset is taken as UTC."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()
