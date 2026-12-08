"""Priority timeblocks API (BIZ-402)."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import Timeblock


def _window_around_now() -> tuple[str, str]:
    now = datetime.now(timezone.utc)          # the Themis timezone defaults to UTC
    return (now - timedelta(minutes=30)).strftime("%H:%M"), (now + timedelta(minutes=30)).strftime("%H:%M")


async def test_create_list_update_and_delete(client, session_factory):
    start, end = _window_around_now()
    r = await client.post("/api/v1/timeblocks", json={"name": "Overnight", "days": [6, 0, 0, 1, 2, 3, 4, 5],
                                                      "start_time": start, "end_time": end, "long_job_minutes": 180})
    assert r.status_code == 201, r.text
    block = r.json()
    assert (block["days"], block["long_job_minutes"], block["enabled"], block["active"]) == ([0, 1, 2, 3, 4, 5, 6], 180, True, True)

    assert [b["id"] for b in (await client.get("/api/v1/timeblocks")).json()] == [block["id"]]
    assert (await client.get("/api/v1/timeblocks/active")).json()["active"]["id"] == block["id"]

    r = await client.patch(f"/api/v1/timeblocks/{block['id']}", json={"enabled": False, "name": "Weekend"})
    assert (r.json()["name"], r.json()["enabled"], r.json()["active"]) == ("Weekend", False, False)
    assert (await client.get("/api/v1/timeblocks/active")).json()["active"] is None
    async with session_factory() as s:
        row = (await s.execute(select(Timeblock))).scalar_one()
        assert (row.name, row.enabled, row.start_time) == ("Weekend", False, start)

    assert (await client.delete(f"/api/v1/timeblocks/{block['id']}")).json() == {"deleted": block["id"]}
    assert (await client.get("/api/v1/timeblocks")).json() == []
    assert (await client.delete(f"/api/v1/timeblocks/{block['id']}")).status_code == 404
    assert (await client.patch(f"/api/v1/timeblocks/{block['id']}", json={"name": "x"})).status_code == 404


@pytest.mark.parametrize("body", [
    {"start_time": "24:00"}, {"end_time": "7:00"}, {"days": []}, {"days": [7]}, {"long_job_minutes": 0}, {"name": ""}, {"name": "   "},
])
async def test_invalid_blocks_are_refused(client, body):
    base = {"name": "Overnight", "days": [0], "start_time": "22:00", "end_time": "06:00"}
    assert (await client.post("/api/v1/timeblocks", json={**base, **body})).status_code == 422
    assert (await client.get("/api/v1/timeblocks")).json() == []


async def test_a_patch_cannot_null_a_field(client):
    block = (await client.post("/api/v1/timeblocks", json={"name": "N", "days": [0], "start_time": "22:00",
                                                           "end_time": "06:00"})).json()
    assert (await client.patch(f"/api/v1/timeblocks/{block['id']}", json={"days": None})).status_code == 422
    assert (await client.patch(f"/api/v1/timeblocks/{block['id']}", json={"start_time": "25:00"})).status_code == 422
    assert (await client.get("/api/v1/timeblocks")).json()[0]["days"] == [0]


async def test_blocks_run_on_the_themis_timezone(client):
    start, end = _window_around_now()                                   # around now in UTC, the default
    await client.post("/api/v1/timeblocks", json={"name": "Now", "days": [0, 1, 2, 3, 4, 5, 6], "start_time": start, "end_time": end})
    assert (await client.get("/api/v1/timeblocks/active")).json()["active"]["name"] == "Now"
    await client.put("/api/v1/settings/queue", json={"timezone": "Asia/Kathmandu"})     # UTC+5:45
    assert (await client.get("/api/v1/timeblocks/active")).json()["active"] is None
    assert (await client.get("/api/v1/timeblocks")).json()[0]["active"] is False


async def test_the_active_block_says_when_it_started_and_ends_and_how_many_waiting_jobs_it_puts_first(client, session_factory):
    from app.models import Job
    from tests.services.test_queue_ordering import seed
    long_, short, unknown, printing, later = await seed(session_factory, {1: {}}, [
        {"position": 1.0, "printers": [1]}, {"position": 2.0, "printers": [1]}, {"position": 3.0, "printers": [1]},
        {"position": 4.0, "printers": [1]}, {"position": 5.0, "printers": [1]}])
    async with session_factory() as s:
        (await s.get(Job, later)).not_before = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()   # not due: not counted
        for jid, secs in ((long_, 4 * 3600), (short, 600), (printing, 5 * 3600)):
            job = await s.get(Job, jid)
            job.estimate_seconds, job.estimate_status = secs, "done"
        (await s.get(Job, printing)).status = "printing"                     # not waiting: not counted
        await s.commit()
    start, end = _window_around_now()
    await client.post("/api/v1/timeblocks", json={"name": "Overnight", "days": [0, 1, 2, 3, 4, 5, 6], "start_time": start,
                                                  "end_time": end, "long_job_minutes": 120})

    body = (await client.get("/api/v1/timeblocks/active")).json()

    assert (body["long_waiting"], body["short_waiting"]) == (1, 2)             # no estimate counts as short
    starts, ends = datetime.fromisoformat(body["starts_at"]), datetime.fromisoformat(body["ends_at"])
    assert (starts.strftime("%H:%M"), ends.strftime("%H:%M")) == (start, end)
    assert starts <= datetime.now(timezone.utc) < ends
