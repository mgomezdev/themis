"""The polled lists read each table once: the number of queries must not grow with the number of rows (third-party review, Jan 2027)."""
from contextlib import contextmanager
from unittest.mock import patch

from sqlalchemy import event

from app.models import Customer, Project, ProjectItem, ProjectLink, UploadedFile


@contextmanager
def _queries(session_factory):
    seen: list[str] = []

    def note(conn, cursor, statement, *_):
        if statement.lstrip().upper().startswith("SELECT"):
            seen.append(statement)
    engine = session_factory.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", note)


async def _count(client, session_factory, url: str) -> int:
    with _queries(session_factory) as seen:
        assert (await client.get(url)).status_code == 200
    return len(seen)


async def test_the_queue(client, create_job, create_printer, upload_3mf, session_factory):
    file_id = await upload_3mf()
    await create_job(file_id, await create_printer())
    one = await _count(client, session_factory, "/api/v1/queue")
    for _ in range(4):
        await create_job(await upload_3mf(f"m{_}.3mf"), await create_printer(name=f"P{_}"))
    assert await _count(client, session_factory, "/api/v1/queue") == one


async def _project(session_factory, n: int) -> None:
    async with session_factory() as s:
        customer = Customer(name=f"C{n}", password_hash="", created_at="t")
        files = [UploadedFile(original_filename=f"f{n}-{i}.stl", relative_path=f"f{n}-{i}.stl", plates=[], uploaded_at="t") for i in range(3)]
        s.add_all([customer, *files])
        await s.flush()
        project = Project(name=f"Project {n}", customer_id=customer.id, created_at=f"2026-01-0{n}", updated_at="t")
        s.add(project)
        await s.flush()
        s.add_all([ProjectItem(project_id=project.id, file_id=f.id, quantity=1, sort_order=i) for i, f in enumerate(files)])
        s.add(ProjectLink(project_id=project.id, url=f"https://example.test/{n}", created_at="t"))
        await s.commit()


async def test_the_project_list(client, session_factory):
    await _project(session_factory, 1)
    one = await _count(client, session_factory, "/api/v1/projects")
    for n in (2, 3, 4):
        await _project(session_factory, n)
    assert await _count(client, session_factory, "/api/v1/projects") == one
    listed = (await client.get("/api/v1/projects")).json()
    # each project still gets its own rows, and the list says what the detail page says
    assert [(p["name"], p["customer_name"], [i["file_name"] for i in p["items"]], [x["url"] for x in p["links"]]) for p in listed] == [
        (f"Project {n}", f"C{n}", [f"f{n}-{i}.stl" for i in range(3)], [f"https://example.test/{n}"]) for n in (4, 3, 2, 1)]
    assert listed[0] == (await client.get(f"/api/v1/projects/{listed[0]['id']}")).json()


async def test_reordering_the_queue(client, create_job, session_factory):
    ids = [await create_job() for _ in range(3)]
    body = {"positions": [{"job_id": i, "queue_position": float(10 - n)} for n, i in enumerate(ids)]}
    r = await client.patch("/api/v1/queue/reorder", json=body)
    assert [j["id"] for j in r.json()] == ids[::-1]
    missing = await client.patch("/api/v1/queue/reorder", json={"positions": [{"job_id": ids[0], "queue_position": 99.0},
                                                                              {"job_id": 9999, "queue_position": 1.0}]})
    assert missing.status_code == 404
    assert [j["id"] for j in (await client.get("/api/v1/queue")).json()] == ids[::-1]          # all or nothing


async def test_a_reorder_reads_its_jobs_in_one_go(client, create_job, session_factory):
    ids = [await create_job() for _ in range(6)]
    counts = []
    for some in (ids[:1], ids):
        with _queries(session_factory) as seen:
            r = await client.patch("/api/v1/queue/reorder", json={"positions": [{"job_id": i, "queue_position": float(n)} for n, i in enumerate(some)]})
        assert r.status_code == 200
        counts.append(len(seen))
        reads = [q for q in seen if "FROM jobs" in q and "jobs.id IN" in q]
    assert counts[0] == counts[1] and len(reads) >= 1


async def test_the_history_limit_is_bounded(client):
    for limit, status in ((0, 422), (-1, 422), (1001, 422), (1, 200), (1000, 200)):
        assert (await client.get("/api/v1/jobs/history", params={"limit": limit})).status_code == status


async def test_the_folder_filter_matches_exactly(client, session_factory):
    async with session_factory() as s:
        s.add_all([UploadedFile(original_filename=p, relative_path=p, folder=p.rpartition("/")[0], plates=[], uploaded_at="t")
                   for p in ("a_b/1.stl", "a_b/sub/2.stl", "aXb/3.stl", "A_B/4.stl", "a_bc/5.stl")])
        await s.commit()
    with patch("app.api.routes.files.get_library_store"):
        listed = (await client.get("/api/v1/files", params={"folder": "a_b"})).json()
    assert sorted(f["relative_path"] for f in listed) == ["a_b/1.stl", "a_b/sub/2.stl"]
    tree = (await client.get("/api/v1/files/tree")).json()
    assert tree["count"] == 5 and tree["children"]["a_b"]["count"] == 2 and tree["children"]["a_b"]["children"]["sub"]["count"] == 1
