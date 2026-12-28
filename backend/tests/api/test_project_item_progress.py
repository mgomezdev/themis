"""BIZ-423 §2: project progress counts items (every copy), not jobs; failed and held show next to it."""
import json

from httpx import AsyncClient
from sqlalchemy import delete, update

from app.models import Job, ProjectItem
from app.services.project_progress import item_progress


class _It:
    def __init__(self, q, c=0, f=0, h=0):
        self.quantity, self.quantity_completed, self.quantity_failed, self.quantity_held = q, c, f, h


def test_item_progress_counts_every_copy_and_rounds_down():
    p = item_progress([_It(5, 2), _It(1, 1, f=1), _It(2, 0, h=1)])
    assert p == {"items_total": 8, "items_complete": 3, "items_failed": 1, "items_held": 1, "items_percent": 37}
    assert item_progress([_It(3, 2)])["items_percent"] == 66                 # 66.7 never reads as 67
    assert item_progress([_It(2, 5)])["items_complete"] == 2                 # over-reported completions are capped
    assert item_progress([])["items_percent"] is None


async def test_project_list_detail_and_customer_page_show_item_progress(client: AsyncClient, upload_3mf, session_factory):
    cust = (await client.post("/api/v1/customers", json={"name": "Acme", "phone": "1"})).json()
    proj = (await client.post("/api/v1/projects", json={"name": "P", "customer_id": cust["id"], "stage": "planning"})).json()
    a = (await client.post(f"/api/v1/projects/{proj['id']}/items", json={"file_id": await upload_3mf("a.3mf"), "quantity": 5})).json()
    b = (await client.post(f"/api/v1/projects/{proj['id']}/items", json={"file_id": await upload_3mf("b.3mf"), "quantity": 1})).json()
    async with session_factory() as s:
        await s.execute(update(ProjectItem).where(ProjectItem.id == a["id"]).values(quantity_completed=3, quantity_failed=1))
        await s.execute(update(ProjectItem).where(ProjectItem.id == b["id"]).values(quantity_held=1))
        await s.commit()

    want = {"items_total": 6, "items_complete": 3, "items_failed": 1, "items_held": 1, "items_percent": 50}
    detail = (await client.get(f"/api/v1/projects/{proj['id']}")).json()
    assert {k: detail[k] for k in want} == want
    listed = next(p for p in (await client.get("/api/v1/projects")).json() if p["id"] == proj["id"])
    assert {k: listed[k] for k in want} == want
    on_customer = (await client.get(f"/api/v1/customers/{cust['id']}")).json()["projects"][0]
    assert {k: on_customer[k] for k in want} == want


async def test_items_say_how_many_copies_are_on_plates_under_way(client: AsyncClient, upload_3mf, session_factory):
    """Parts share plates, so counts come from each job's plate. Queued, blocked, failed, cancelled and reported jobs hold none."""
    proj = (await client.post("/api/v1/projects", json={"name": "P", "stage": "planning"})).json()
    file_id = await upload_3mf("a.3mf")
    a, b = [(await client.post(f"/api/v1/projects/{proj['id']}/items", json={"file_id": file_id, "quantity": q})).json()
            for q in (10, 3)]
    assert a["quantity_in_progress"] == 0

    async def job(status: str, plate: dict, outcome: str | None = None) -> int:
        async with session_factory() as s:
            row = Job(uploaded_file_id=file_id, plate_number=1, status=status, outcome=outcome, project_id=proj["id"],
                      project_item_quantities=json.dumps(plate), created_at="x", updated_at="x")
            s.add(row)
            await s.commit()
            return row.id

    async def counts() -> list[int]:
        items = (await client.get(f"/api/v1/projects/{proj['id']}")).json()["items"]
        return [i["quantity_in_progress"] for i in items]

    printing = await job("printing", {a["id"]: 2, b["id"]: 1})
    for status in ("slicing", "uploading", "paused"):
        await job(status, {a["id"]: 1})
    await job("complete", {a["id"]: 1})                             # printed, plate not cleared yet
    await job("complete", {a["id"]: 1}, outcome="reviewed")         # reported: its copies are in quantity_completed
    for status in ("queued", "blocked", "failed", "cancelled"):
        await job(status, {a["id"]: 1, b["id"]: 1})
    assert await counts() == [6, 1]
    patched = await client.put(f"/api/v1/projects/{proj['id']}/items/{a['id']}", json={"quantity": 9})
    assert patched.json()["quantity_in_progress"] == 6

    async with session_factory() as s:                              # only 2 of a's 9 are left
        await s.execute(update(ProjectItem).where(ProjectItem.id == a["id"]).values(quantity_completed=7))
        await s.execute(delete(Job).where(Job.id == printing))
        await s.commit()
    assert await counts() == [2, 0]


async def test_project_totals_keep_printed_and_sliced_only_apart(client: AsyncClient, upload_3mf, session_factory):
    """A job's time and grams are set when it is sliced: they count as printed only once the job completes."""
    proj = (await client.post("/api/v1/projects", json={"name": "P", "stage": "planning"})).json()
    file_id = await upload_3mf("a.3mf")
    async with session_factory() as s:
        for status, grams, secs in (("complete", 10, 100), ("printing", 20, 200), ("sliced", 30, 300),
                                    ("cancelled", 40, 400), ("failed", 50, 500)):
            s.add(Job(uploaded_file_id=file_id, plate_number=1, status=status, project_id=proj["id"],
                      actual_filament_grams=grams, actual_seconds=secs, created_at="x", updated_at="x"))
        await s.commit()
    got = (await client.get(f"/api/v1/projects/{proj['id']}")).json()
    assert (got["actual_filament_grams"], got["actual_seconds"]) == (10, 100)
    assert (got["sliced_unprinted_filament_grams"], got["sliced_unprinted_seconds"]) == (50, 500)


async def test_a_projects_plates_are_numbered_the_same_on_every_job_list(client: AsyncClient, upload_3mf, session_factory):
    """Each pack starts again at plate 1 of its own file, so the project's own numbering is what tells plates apart."""
    proj = (await client.post("/api/v1/projects", json={"name": "P", "stage": "planning"})).json()
    other = (await client.post("/api/v1/projects", json={"name": "Q", "stage": "planning"})).json()
    order = (await client.post("/api/v1/orders", json={"order_type": "internal", "customer": "me", "title": "O"})).json()
    file_id = await upload_3mf("a.3mf")
    async with session_factory() as s:
        rows = [Job(uploaded_file_id=file_id, plate_number=1, status=status, project_id=pid, queue_position=n,
                    order_id=order["id"] if pid == proj["id"] else None, created_at="x", updated_at="x")
                for n, (status, pid) in enumerate((("complete", proj["id"]), ("cancelled", proj["id"]),
                                                   ("queued", proj["id"]), ("queued", None), ("queued", other["id"])))]
        for row in rows:
            s.add(row)
            await s.flush()
        ids = [row.id for row in rows]
        await s.commit()
    done, cancelled, queued, loose, elsewhere = ids

    def places(jobs: list[dict]) -> dict:
        return {j["id"]: (j["project_plate_number"], j["project_plate_count"]) for j in jobs}

    want = {done: (1, 2), cancelled: (None, None), queued: (2, 2), loose: (None, None), elsewhere: (1, 1)}
    assert places((await client.get("/api/v1/jobs")).json()) == want
    assert places((await client.get(f"/api/v1/projects/{proj['id']}/jobs")).json()) == {k: want[k] for k in (done, cancelled, queued)}
    assert places((await client.get("/api/v1/queue")).json()) == {k: want[k] for k in (queued, loose, elsewhere)}
    assert places((await client.get("/api/v1/jobs/history")).json()) == {k: want[k] for k in (done, cancelled)}
    assert places([(await client.get(f"/api/v1/jobs/{queued}")).json()]) == {queued: (2, 2)}
    assert places([(await client.get(f"/api/v1/jobs/{queued}/details")).json()]) == {queued: (2, 2)}
    assert places((await client.get(f"/api/v1/orders/{order['id']}")).json()["jobs"]) == {k: want[k] for k in (done, queued)}
