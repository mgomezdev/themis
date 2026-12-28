"""The customer, portal, order, payment, labour and public response models must pass through every state their data can be in
(type-safety R5).

A customer may have no projects, phone, company or notes; a project no price, jobs or payments; an order no jobs or parts and no amount
paid; a payment no note (and no `project_name` outside the customer history); a portal project no quote. Each model is round-tripped
from the sparsest dict its route can return (serialised the way the routes do: `exclude_unset`), and the routes are driven through
those bare states. The portal and public models are whitelists for unauthenticated readers: a key they do not declare is dropped."""
from httpx import AsyncClient

from app.api.schemas.common import DeletedOut
from app.api.schemas.customer_portal import PortalProjectOut
from app.api.schemas.customers import (
    CustomerDeletedOut, CustomerDetailOut, CustomerListItemOut, CustomerOut, LinkedOut, UnlinkedProjectOut,
)
from app.api.schemas.orders import OrderOut
from app.api.schemas.payments import LaborOut, PaymentOut
from app.api.schemas.public import PublicProjectOut

_CUSTOMER = {"id": 1, "name": "N", "email": "n@x.io", "enabled": True, "created_at": "t", "phone": None, "company": None,
             "notes": None, "has_password": False}
_WINDOW = {"project_count": 0, "revenue": 0, "expenses": 0, "expense_breakdown": {"filament": 0, "machine": 0, "labour": 0, "parts": 0},
           "profit": 0, "billed": 0, "outstanding": 0}
_COSTS = {"filament": 0, "machine": 0.0, "labour": 0.0, "parts": 0.0, "machine_hours": 0.0, "labour_hours": 0.0, "total": 0.0}
_ORDER = {"id": 1, "order_type": "internal", "customer": "", "title": "T", "due_date": None, "notes": None, "on_hold": False,
          "parts": [], "amount_paid": None, "payment_status": "unpaid", "filament_cost_total": None, "status": "queued",
          "progress": 0.0, "job_count": 0, "created_at": "t", "updated_at": "t"}
_PORTAL = {"id": 1, "name": "P", "notes": None, "stage": "draft", "due_date": None, "created_at": "t", "updated_at": "t",
           "items": [], "jobs": [], "jobs_total": 0, "jobs_complete": 0, "quote": None}
_PUBLIC = {"name": "P", "due_date": None, "on_hold": False, "items": [], "parts": [], "links": [], "jobs_total": 0,
           "jobs_complete": 0, "estimate_seconds_remaining": None, "updated_at": "t"}


def _round_trip(model, data):
    return model.model_validate(data).model_dump(mode="json", exclude_unset=True, by_alias=True)


def test_a_bare_customer_round_trips_as_account_list_item_and_detail():
    assert _round_trip(CustomerOut, _CUSTOMER) == _CUSTOMER
    listed = {**_CUSTOMER, "project_count": 0, "active_project_count": 0, "outstanding": 0, "last_project_at": None}
    assert _round_trip(CustomerListItemOut, listed) == listed
    detail = {**_CUSTOMER, "projects": [], "jobs": [], "financials": {"windows": {k: _WINDOW for k in ("30d", "60d", "90d", "all")},
                                                          "unpriced_unpaid": 0}}
    out = _round_trip(CustomerDetailOut, detail)
    assert out == detail and type(out["financials"]["windows"]["all"]["revenue"]) is int


def test_a_customer_project_summary_keeps_numbers_and_costs():
    project = {"id": 1, "name": "P", "stage": "draft", "on_hold": False, "due_date": None, "created_at": "t", "updated_at": "t",
               "jobs_total": 0, "jobs_complete": 0, "items_total": 0, "items_complete": 0, "items_failed": 0, "items_held": 0,
               "items_percent": None, "status": "pending", "price": None, "amount_paid": None,
               "payment_status": "unpaid", "filament_cost_total": None, "costs": _COSTS, "outstanding": 0.0}
    body = {**_CUSTOMER, "jobs": [], "projects": [project, {**project, "price": 5, "amount_paid": 2.5, "outstanding": 2.5}],
            "financials": {"windows": {"all": {**_WINDOW, "revenue": 2.5}}, "unpriced_unpaid": 1}}
    out = _round_trip(CustomerDetailOut, body)
    assert out == body and type(out["projects"][1]["price"]) is int and type(out["projects"][0]["outstanding"]) is float


def test_unlinked_linked_and_deleted_round_trip():
    row = {"project_id": 1, "project_name": "P", "customer_text": "Acme", "created_at": "t", "suggested_customer_id": None}
    assert _round_trip(UnlinkedProjectOut, row) == row
    assert _round_trip(LinkedOut, {"linked": 0}) == {"linked": 0}
    assert _round_trip(CustomerDeletedOut, {"deleted": 1, "projects_unlinked": 0}) == {"deleted": 1, "projects_unlinked": 0}
    assert _round_trip(DeletedOut, {"deleted": 4}) == {"deleted": 4}


def test_a_payment_has_project_name_only_in_the_customer_history():
    pay = {"id": 1, "project_id": 2, "amount": 5.0, "received_on": "2026-01-01", "method": "cash", "note": None, "created_at": "t"}
    assert _round_trip(PaymentOut, pay) == pay                                   # no `project_name` key
    named = {**pay, "project_name": "P"}
    assert _round_trip(PaymentOut, named) == named
    labour = {"id": 1, "project_id": 2, "minutes": 5, "logged_on": "2026-01-01", "note": None, "created_at": "t"}
    assert _round_trip(LaborOut, labour) == labour


def test_an_order_has_jobs_only_on_the_single_order_routes_and_keeps_free_form_parts():
    assert _round_trip(OrderOut, _ORDER) == _ORDER                               # no `jobs` key (list route)
    full = {**_ORDER, "amount_paid": 3, "parts": [{"id": "a", "name": "x"}, {"legacy": 1}],
            "jobs": [{"id": 1, "name": None, "status": "queued", "plate_number": 1, "project_plate_number": None, "project_plate_count": None, "uploaded_file_id": 2, "queue_position": None}]}
    out = _round_trip(OrderOut, full)
    assert out == full and type(out["amount_paid"]) is int


def test_a_portal_project_without_a_quote_and_with_one_round_trips():
    assert _round_trip(PortalProjectOut, _PORTAL) == _PORTAL
    full = {**_PORTAL, "items": [{"id": 1, "filename": "a.3mf", "quantity": 1}],
            "jobs": [{"id": 1, "status": "complete", "plate_number": 1, "created_at": "t", "completed_at": None,
                      "estimate_seconds": None}],
            "quote": {"price": 5, "paid": 0.0, "balance": 5.0, "accepted_at": None,
                      "payments": [{"id": 1, "received_on": "2026-01-01", "amount": 1.0, "method": "cash"}]}}
    out = _round_trip(PortalProjectOut, full)
    assert out == full and type(out["quote"]["price"]) is int


def test_the_unauthenticated_models_drop_keys_they_do_not_declare():
    leaky = {**_PORTAL, "costs": {"total": 1}, "jobs": [{"id": 1, "status": "queued", "plate_number": 1, "created_at": "t",
                                                         "completed_at": None, "estimate_seconds": 1, "assigned_printer_id": 3}]}
    out = _round_trip(PortalProjectOut, leaky)
    assert "costs" not in out and "assigned_printer_id" not in out["jobs"][0]
    assert _round_trip(PublicProjectOut, {**_PUBLIC, "notes": "internal", "share_token": "t"}) == _PUBLIC


def test_a_bare_public_project_round_trips():
    assert _round_trip(PublicProjectOut, _PUBLIC) == _PUBLIC
    full = {**_PUBLIC, "estimate_seconds_remaining": 90, "items": [{"name": "a", "quantity": 1, "quantity_completed": 0}],
            "parts": [{"name": "p", "quantity": 2}], "links": [{"url": "https://x.io", "label": None}]}
    assert _round_trip(PublicProjectOut, full) == full


async def _login(client: AsyncClient) -> dict:
    await client.post("/api/v1/customers", json={"name": "A", "email": "a@x.io", "password": "pw1"})
    return {"X-Api-Key": (await client.post("/api/v1/auth/login", json={"email": "a@x.io", "password": "pw1"})).json()["key"]}


async def test_a_bare_customer_and_its_empty_views_are_served(client: AsyncClient):
    body = (await client.post("/api/v1/customers", json={"name": "Bare", "email": "bare@x.io"})).json()
    assert body["phone"] is None and body["has_password"] is False
    cid = body["id"]
    listed = (await client.get("/api/v1/customers")).json()[0]
    assert listed["project_count"] == 0 and listed["last_project_at"] is None and listed["outstanding"] == 0
    detail = (await client.get(f"/api/v1/customers/{cid}")).json()
    assert detail["projects"] == [] and sorted(detail["financials"]["windows"]) == ["30d", "60d", "90d", "all"]
    assert detail["financials"]["windows"]["all"]["expense_breakdown"] == {"filament": 0, "machine": 0, "labour": 0, "parts": 0}
    assert (await client.get(f"/api/v1/customers/{cid}/payments")).json() == []
    assert (await client.get("/api/v1/customers/unlinked-projects")).json() == []
    assert (await client.post("/api/v1/customers/link-projects", json={"links": []})).json() == {"linked": 0}
    assert (await client.patch(f"/api/v1/customers/{cid}", json={"phone": "1"})).json()["phone"] == "1"
    assert (await client.delete(f"/api/v1/customers/{cid}")).json() == {"deleted": cid, "projects_unlinked": 0}


async def test_a_customer_with_a_bare_project_and_payments(client: AsyncClient):
    cid = (await client.post("/api/v1/customers", json={"name": "C", "email": "c@x.io"})).json()["id"]
    pid = (await client.post("/api/v1/projects", json={"name": "P", "customer_id": cid})).json()["id"]
    detail = (await client.get(f"/api/v1/customers/{cid}")).json()
    assert detail["projects"][0]["price"] is None and detail["projects"][0]["costs"]["total"] == 0
    assert detail["financials"]["unpriced_unpaid"] == 1
    pay = (await client.post(f"/api/v1/projects/{pid}/payments", json={"amount": 5})).json()
    assert "project_name" not in pay and pay["note"] is None
    assert "project_name" not in (await client.get(f"/api/v1/projects/{pid}/payments")).json()[0]
    assert "project_name" not in (await client.patch(f"/api/v1/projects/{pid}/payments/{pay['id']}", json={"note": "n"})).json()
    assert (await client.get(f"/api/v1/customers/{cid}/payments")).json()[0]["project_name"] == "P"
    assert (await client.delete(f"/api/v1/projects/{pid}/payments/{pay['id']}")).json() == {"deleted": pay["id"]}
    labour = (await client.post(f"/api/v1/projects/{pid}/labor", json={"minutes": 5})).json()
    assert labour["note"] is None and (await client.get(f"/api/v1/projects/{pid}/labor")).json() == [labour]
    assert (await client.delete(f"/api/v1/projects/{pid}/labor/{labour['id']}")).json() == {"deleted": labour["id"]}


async def test_a_bare_order_has_jobs_only_on_the_single_order_routes(client: AsyncClient):
    order = (await client.post("/api/v1/orders", json={"order_type": "internal", "customer": "", "title": "T"})).json()
    assert order["jobs"] == [] and order["parts"] == [] and order["amount_paid"] is None and order["filament_cost_total"] is None
    assert "jobs" not in (await client.get("/api/v1/orders")).json()[0]
    assert (await client.get(f"/api/v1/orders/{order['id']}")).json()["jobs"] == []
    patched = (await client.patch(f"/api/v1/orders/{order['id']}", json={"notes": "n"})).json()
    assert patched["notes"] == "n" and patched["jobs"] == []


async def test_a_portal_draft_has_no_quote_and_a_bare_shared_project_is_public(client: AsyncClient):
    headers = await _login(client)
    draft = (await client.post("/api/v1/customer/projects", json={"name": "D"}, headers=headers)).json()
    assert draft["quote"] is None and draft["items"] == [] and draft["jobs"] == [] and draft["notes"] is None
    assert (await client.get("/api/v1/customer/projects", headers=headers)).json() == [draft]
    assert (await client.patch(f"/api/v1/customer/projects/{draft['id']}", json={"notes": "n"}, headers=headers)).json()["notes"] == "n"

    pid = (await client.post("/api/v1/projects", json={"name": "Shared"})).json()["id"]
    token = (await client.put(f"/api/v1/projects/{pid}/share")).json()["token"]
    public = (await client.get(f"/api/v1/public/projects/{token}")).json()
    assert public == {**_PUBLIC, "name": "Shared", "updated_at": public["updated_at"]}
