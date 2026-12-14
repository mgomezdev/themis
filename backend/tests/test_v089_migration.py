"""v089: quiet hours become availability schedules (inverted window, shared per window, enforced once); down restores them."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.migrations import v089_availability_schedules as migration


def _quiet_window(contains_now: bool) -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    if contains_now:
        return (now - timedelta(minutes=30)).strftime("%H:%M"), (now + timedelta(minutes=30)).strftime("%H:%M")
    return (now + timedelta(minutes=60)).strftime("%H:%M"), (now + timedelta(minutes=120)).strftime("%H:%M")


async def test_v089_turns_quiet_hours_into_schedules_and_down_restores_them(tmp_path, monkeypatch):
    quiet_now, quiet_later = _quiet_window(True), _quiet_window(False)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE queue_config (id INTEGER PRIMARY KEY)"))
            await conn.execute(text("INSERT INTO queue_config VALUES (1)"))
            await conn.execute(text("CREATE TABLE printers (id INTEGER PRIMARY KEY, queue_on BOOLEAN NOT NULL, "
                                    "queue_paused_reason TEXT, quiet_start TEXT, quiet_end TEXT)"))
            await conn.execute(text("INSERT INTO printers VALUES (1, 1, NULL, :s, :e), (2, 1, NULL, :s, :e), "
                                    "(3, 1, NULL, :ls, :le), (4, 1, NULL, NULL, NULL), (5, 0, 'Paused after 3 failed prints', :s, :e)"),
                               {"s": quiet_now[0], "e": quiet_now[1], "ls": quiet_later[0], "le": quiet_later[1]})
            monkeypatch.setenv("TZ", "UTC")            # the zone quiet hours ran in (TZ beats /etc for _server_zone)
            await migration.up(conn)
            await migration.up(conn)                   # a second run changes nothing

            assert (await conn.execute(text("SELECT timezone FROM queue_config"))).scalar_one() == "UTC"
            scheds = (await conn.execute(text("SELECT id, name, start_time, end_time FROM availability_schedules ORDER BY id"))).all()
            assert [(s[2], s[3]) for s in scheds] == [(quiet_now[1], quiet_now[0]), (quiet_later[1], quiet_later[0])]
            assert scheds[0][1] == f"Available {quiet_now[1]}–{quiet_now[0]}"
            rows = {r[0]: r[1:] for r in (await conn.execute(text(
                "SELECT id, schedule_id, queue_on, queue_paused_reason, schedule_paused FROM printers"))).all()}
            off = f"Off schedule: {scheds[0][1]}"
            assert rows[1] == (scheds[0][0], 0, off, 0)             # inside quiet hours now: queue switched off, once
            assert rows[2] == (scheds[0][0], 0, off, 0)             # same window, same schedule
            assert rows[3] == (scheds[1][0], 1, None, 0)            # outside quiet hours: left on
            assert rows[4] == (None, 1, None, 0)                    # no quiet hours: no schedule
            assert rows[5] == (scheds[0][0], 0, "Paused after 3 failed prints", 0)   # already off: its reason is kept
            cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(printers)"))).all()}
            assert "quiet_start" not in cols and "schedule_last_event_at" in cols

            await migration.down(conn)
            back = {r[0]: r[1:] for r in (await conn.execute(text("SELECT id, quiet_start, quiet_end FROM printers"))).all()}
            assert back == {1: quiet_now, 2: quiet_now, 3: quiet_later, 4: (None, None), 5: quiet_now}
            assert (await conn.execute(text(
                "SELECT count(*) FROM sqlite_master WHERE name = 'availability_schedules'"))).scalar_one() == 0
    finally:
        await engine.dispose()


def test_the_timezone_comes_from_the_server_clock(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert migration._server_zone() == "Asia/Tokyo"
    monkeypatch.setenv("TZ", ":America/Chicago")                    # the POSIX ":" form
    assert migration._server_zone() == "America/Chicago"
