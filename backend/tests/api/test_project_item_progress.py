"""BIZ-423 §2: project progress counts items (every copy), not jobs; failed and held show next to it."""
from httpx import AsyncClient
from sqlalchemy import update

from app.models import ProjectItem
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
