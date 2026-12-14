"""BIZ-423 §3: a customer needs email or phone, and name or company. Email is optional, unique when given; no email, no portal login."""
import pytest
from httpx import AsyncClient
from sqlalchemy import text

from app.database import get_session
from app.main import app


@pytest.mark.parametrize("body", [
    {"name": "A"},                                    # no way to reach them
    {"name": "A", "email": "", "phone": "  "},        # blanks don't count
    {"email": "a@x.test"},                            # nothing to call them
    {"name": " ", "company": "", "phone": "1"},
])
async def test_create_rejects_a_customer_missing_contact_or_name(client: AsyncClient, body):
    r = await client.post("/api/v1/customers", json=body)
    assert r.status_code == 422, r.text
    assert (await client.get("/api/v1/customers")).json() == []


async def test_create_with_phone_only_and_company_only(client: AsyncClient):
    r = await client.post("/api/v1/customers", json={"company": "Acme", "phone": "555"})
    assert r.status_code == 201, r.text
    c = r.json()
    assert (c["email"], c["name"], c["company"], c["phone"]) == (None, "", "Acme", "555")
    detail = (await client.get(f"/api/v1/customers/{c['id']}")).json()
    assert detail["email"] is None and detail["company"] == "Acme"


async def test_several_customers_without_email_and_email_stays_unique(client: AsyncClient):
    for i in range(2):
        assert (await client.post("/api/v1/customers", json={"name": f"N{i}", "phone": str(i)})).status_code == 201
    assert (await client.post("/api/v1/customers", json={"name": "A", "email": "a@x.test"})).status_code == 201
    r = await client.post("/api/v1/customers", json={"name": "B", "email": " A@X.test "})
    assert r.status_code == 409


async def test_patch_cannot_remove_the_last_contact_or_name(client: AsyncClient):
    c = (await client.post("/api/v1/customers", json={"name": "A", "email": "a@x.test"})).json()
    assert (await client.patch(f"/api/v1/customers/{c['id']}", json={"email": ""})).status_code == 422
    assert (await client.patch(f"/api/v1/customers/{c['id']}", json={"name": ""})).status_code == 422
    after = (await client.get(f"/api/v1/customers/{c['id']}")).json()
    assert (after["name"], after["email"]) == ("A", "a@x.test")   # a rejected patch changes nothing
    r = await client.patch(f"/api/v1/customers/{c['id']}", json={"email": "", "phone": "9", "name": "", "company": "Co"})
    assert r.status_code == 200, r.text
    assert (r.json()["email"], r.json()["phone"], r.json()["name"], r.json()["company"]) == (None, "9", "", "Co")


async def test_customer_without_email_cannot_sign_in_and_clearing_email_ends_sessions(client: AsyncClient):
    c = (await client.post("/api/v1/customers", json={"name": "A", "email": "a@x.test", "password": "pw1", "phone": "1"})).json()
    key = (await client.post("/api/v1/auth/login", json={"email": "a@x.test", "password": "pw1"})).json()["key"]
    me = (await client.get("/api/v1/auth/me", headers={"X-Api-Key": key})).json()
    assert me["role"] == "customer"
    assert (await client.patch(f"/api/v1/customers/{c['id']}", json={"email": ""})).status_code == 200
    assert (await client.get("/api/v1/auth/me", headers={"X-Api-Key": key})).json()["role"] is None
    r = await client.post("/api/v1/auth/login", json={"email": "a@x.test", "password": "pw1"})
    assert r.status_code == 401


async def test_project_shows_company_when_the_customer_has_no_name(client: AsyncClient):
    c = (await client.post("/api/v1/customers", json={"company": "Acme", "phone": "1"})).json()
    p = (await client.post("/api/v1/projects", json={"name": "P", "customer_id": c["id"]})).json()
    assert p["customer_name"] == "Acme"


async def test_customers_email_column_is_nullable_in_the_schema(client: AsyncClient):
    gen = app.dependency_overrides[get_session]()
    session = await gen.__anext__()
    cols = {r[1]: r[3] for r in (await session.execute(text("PRAGMA table_info(customers)"))).fetchall()}
    await gen.aclose()
    assert cols["email"] == 0
