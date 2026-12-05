"""Printer availability schedules (BIZ-403) replace quiet hours (BIZ-167), and schedules/timeblocks get an explicit timezone.

* `availability_schedules` (daily available window); `printers.schedule_id` / `schedule_paused` / `schedule_last_event_at`.
* `queue_config.timezone`: set to the zone this server's clock is in (quiet hours ran on it), else UTC.
* Each printer's quiet hours (unavailable start..end) become a schedule's available window end..start; printers with the same
  window share one schedule. The current window is enforced once, so a printer inside its quiet hours ends up with its queue off
  (it was not taking work anyway), then events take over.
* `printers.quiet_start` / `quiet_end` are dropped. `down` restores them from the schedules."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 89
name = "availability_schedules"
reshapes_schema = True   # `down` re-adds the quiet-hours columns, so the generic "rollback only removes schema" check skips it


def _server_zone() -> str:
    """The IANA name of this server's local zone (TZ, /etc/timezone, the /etc/localtime link), else UTC."""
    from zoneinfo import ZoneInfo
    candidates = [os.environ.get("TZ", "").lstrip(":")]
    try:
        candidates.append(Path("/etc/timezone").read_text().strip())
    except OSError:
        pass
    try:
        link = os.readlink("/etc/localtime")
        if "zoneinfo/" in link:
            candidates.append(link.split("zoneinfo/", 1)[1])
    except OSError:
        pass
    for c in candidates:
        if c:
            try:
                ZoneInfo(c)
                return c
            except Exception:
                continue
    return "UTC"


async def _cols(conn: AsyncConnection, table: str) -> set[str]:
    return {r[1] for r in (await conn.execute(text(f"PRAGMA table_info({table})"))).fetchall()}


def _in_window(start: str, end: str, local: datetime) -> bool:
    s = int(start[:2]) * 60 + int(start[3:5])
    e = int(end[:2]) * 60 + int(end[3:5])
    m = local.hour * 60 + local.minute
    return s <= m < e if s < e else (m >= s or m < e)


async def up(conn: AsyncConnection) -> None:
    await conn.execute(text("""
        CREATE TABLE IF NOT EXISTS availability_schedules (
            id INTEGER PRIMARY KEY,
            name VARCHAR(80) NOT NULL,
            start_time VARCHAR(5) NOT NULL,
            end_time VARCHAR(5) NOT NULL,
            created_at VARCHAR(32) NOT NULL
        )"""))
    pcols = await _cols(conn, "printers")
    if "schedule_id" not in pcols:
        # plain integer, no FK: SQLite cannot drop a column a FK names, and `down` must; deleting a schedule detaches its printers in code
        await conn.execute(text("ALTER TABLE printers ADD COLUMN schedule_id INTEGER"))
    if "schedule_paused" not in pcols:
        await conn.execute(text("ALTER TABLE printers ADD COLUMN schedule_paused BOOLEAN NOT NULL DEFAULT 0"))
    if "schedule_last_event_at" not in pcols:
        await conn.execute(text("ALTER TABLE printers ADD COLUMN schedule_last_event_at VARCHAR(40)"))
    zone_name = _server_zone()
    if "timezone" not in await _cols(conn, "queue_config"):
        await conn.execute(text("ALTER TABLE queue_config ADD COLUMN timezone VARCHAR(64) NOT NULL DEFAULT 'UTC'"))
        await conn.execute(text("UPDATE queue_config SET timezone = :z"), {"z": zone_name})

    if "quiet_start" in pcols:
        from zoneinfo import ZoneInfo
        now = datetime.now(timezone.utc)
        local = now.astimezone(ZoneInfo(zone_name))
        rows = (await conn.execute(text(
            "SELECT id, quiet_start, quiet_end, queue_on FROM printers "
            "WHERE quiet_start IS NOT NULL AND quiet_end IS NOT NULL AND quiet_start != quiet_end ORDER BY id"))).fetchall()
        made: dict[tuple[str, str], tuple[int, str]] = {}
        for pid, q_start, q_end, queue_on in rows:
            window = (q_end, q_start)                      # available from the end of quiet hours to their start
            if window not in made:
                sched_name = f"Available {q_end}–{q_start}"
                res = await conn.execute(text(
                    "INSERT INTO availability_schedules (name, start_time, end_time, created_at) VALUES (:n, :s, :e, :c)"),
                    {"n": sched_name, "s": q_end, "e": q_start, "c": now.isoformat()})
                made[window] = (res.lastrowid, sched_name)
            sid, sched_name = made[window]
            await conn.execute(text("UPDATE printers SET schedule_id = :s, schedule_paused = 0, schedule_last_event_at = :t "
                                    "WHERE id = :p"), {"s": sid, "t": now.isoformat(), "p": pid})
            if queue_on and not _in_window(q_end, q_start, local):
                await conn.execute(text("UPDATE printers SET queue_on = 0, queue_paused_reason = :r WHERE id = :p"),
                                   {"r": f"Off schedule: {sched_name}", "p": pid})
        await conn.execute(text("ALTER TABLE printers DROP COLUMN quiet_start"))
        await conn.execute(text("ALTER TABLE printers DROP COLUMN quiet_end"))


async def down(conn: AsyncConnection) -> None:
    pcols = await _cols(conn, "printers")
    if "quiet_start" not in pcols:
        await conn.execute(text("ALTER TABLE printers ADD COLUMN quiet_start TEXT"))
        await conn.execute(text("ALTER TABLE printers ADD COLUMN quiet_end TEXT"))
    if "schedule_id" in pcols:
        await conn.execute(text(
            "UPDATE printers SET quiet_start = (SELECT end_time FROM availability_schedules s WHERE s.id = printers.schedule_id), "
            "quiet_end = (SELECT start_time FROM availability_schedules s WHERE s.id = printers.schedule_id) "
            "WHERE schedule_id IS NOT NULL"))
        for col in ("schedule_id", "schedule_paused", "schedule_last_event_at"):
            await conn.execute(text(f"ALTER TABLE printers DROP COLUMN {col}"))
    if "timezone" in await _cols(conn, "queue_config"):
        await conn.execute(text("ALTER TABLE queue_config DROP COLUMN timezone"))
    await conn.execute(text("DROP TABLE IF EXISTS availability_schedules"))
