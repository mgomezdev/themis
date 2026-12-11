import pytest


@pytest.mark.asyncio
async def test_create_and_list_general_item(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Wash build plate",
        "scope": "general",
        "triggers": [{"trigger_type": "job_count", "amount": 10, "unit": None}],
    })
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["name"] == "Wash build plate"
    assert item["scope"] == "general"
    assert len(item["triggers"]) == 1
    assert item["triggers"][0]["trigger_type"] == "job_count"

    r = await client.get("/api/v1/maintenance/items")
    assert r.status_code == 200
    assert any(i["name"] == "Wash build plate" for i in r.json())


@pytest.mark.asyncio
async def test_create_model_scoped_item_requires_vendor_and_model(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "AMS desiccant", "scope": "model", "triggers": [],
    })
    assert r.status_code == 422

    r = await client.post("/api/v1/maintenance/items", json={
        "name": "AMS desiccant", "scope": "model",
        "machine_vendor": "Bambu Lab", "machine_model": "X1 Carbon",
        "triggers": [{"trigger_type": "calendar", "amount": 2, "unit": "months"}],
    })
    assert r.status_code == 201, r.text
    assert r.json()["machine_vendor"] == "Bambu Lab"


@pytest.mark.asyncio
async def test_update_item_patches_fields(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Clean fans", "scope": "general",
        "triggers": [{"trigger_type": "calendar", "amount": 3, "unit": "months"}],
    })
    item_id = r.json()["id"]

    r = await client.patch(f"/api/v1/maintenance/items/{item_id}", json={"enabled": False})
    assert r.status_code == 200
    assert r.json()["enabled"] is False


@pytest.mark.asyncio
async def test_update_missing_item_404(client):
    r = await client.patch("/api/v1/maintenance/items/999", json={"enabled": False})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_patch_scope_to_model_without_vendor_and_model_422(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Lube rods", "scope": "general",
        "triggers": [{"trigger_type": "calendar", "amount": 6, "unit": "months"}],
    })
    item_id = r.json()["id"]

    r = await client.patch(f"/api/v1/maintenance/items/{item_id}", json={"scope": "model"})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_patch_scope_to_general_clears_vendor_and_model(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Nozzle swap", "scope": "model",
        "machine_vendor": "Prusa", "machine_model": "MK4",
        "triggers": [{"trigger_type": "job_count", "amount": 200, "unit": None}],
    })
    item_id = r.json()["id"]

    r = await client.patch(f"/api/v1/maintenance/items/{item_id}", json={"scope": "general"})
    assert r.status_code == 200
    body = r.json()
    assert body["scope"] == "general"
    assert body["machine_vendor"] is None
    assert body["machine_model"] is None


@pytest.mark.asyncio
async def test_create_item_invalid_trigger_type_422(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Bad trigger", "scope": "general",
        "triggers": [{"trigger_type": "weekly", "amount": 1, "unit": None}],
    })
    assert r.status_code == 422
    assert (await client.get("/api/v1/maintenance/items")).json() == []  # nothing half-created


@pytest.mark.asyncio
async def test_delete_item_cascades(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Check belts", "scope": "general",
        "triggers": [{"trigger_type": "calendar", "amount": 2, "unit": "months"}],
    })
    item_id = r.json()["id"]

    r = await client.delete(f"/api/v1/maintenance/items/{item_id}")
    assert r.status_code == 200
    assert r.json()["deleted"] == item_id

    r = await client.get("/api/v1/maintenance/items")
    assert all(i["id"] != item_id for i in r.json())


@pytest.mark.asyncio
async def test_replace_triggers(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Wash plate", "scope": "general",
        "triggers": [{"trigger_type": "job_count", "amount": 10, "unit": None}],
    })
    item_id = r.json()["id"]

    r = await client.put(f"/api/v1/maintenance/items/{item_id}/triggers", json={
        "triggers": [
            {"trigger_type": "job_count", "amount": 15, "unit": None},
            {"trigger_type": "calendar", "amount": 1, "unit": "months"},
        ]
    })
    assert r.status_code == 200
    triggers = r.json()["triggers"]
    assert len(triggers) == 2
    assert {t["trigger_type"] for t in triggers} == {"job_count", "calendar"}


@pytest.mark.asyncio
async def test_replace_triggers_rejects_invalid_trigger_type(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Wash plate", "scope": "general",
        "triggers": [{"trigger_type": "job_count", "amount": 10, "unit": None}],
    })
    item_id = r.json()["id"]

    r = await client.put(f"/api/v1/maintenance/items/{item_id}/triggers", json={
        "triggers": [{"trigger_type": "weekly", "amount": 1, "unit": None}]
    })
    assert r.status_code == 422
    (item,) = (await client.get("/api/v1/maintenance/items")).json()  # original trigger kept, not wiped
    assert [(t["trigger_type"], t["amount"]) for t in item["triggers"]] == [("job_count", 10)]


@pytest.mark.asyncio
async def test_templates_endpoint_returns_common_items(client):
    r = await client.get("/api/v1/maintenance/templates")
    assert r.status_code == 200
    templates = r.json()
    assert len(templates) >= 8
    assert any(t["name"] == "Wash build plate" for t in templates)


@pytest.mark.asyncio
async def test_status_endpoint_shows_due_general_item(client):
    r = await client.post("/api/v1/printers", json={
        "name": "P1", "printer_type": "elegoo_centauri",
        "connection_config": {"ip_address": "10.0.0.5"},
    })
    printer_id = r.json()["id"]

    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Wash plate", "scope": "general",
        "triggers": [{"trigger_type": "job_count", "amount": 0, "unit": None}],
    })
    assert r.status_code == 201, r.text

    r = await client.get("/api/v1/maintenance/status")
    assert r.status_code == 200
    rows = [row for row in r.json() if row["printer_id"] == printer_id]
    assert len(rows) == 1
    assert rows[0]["due"] is True  # threshold 0 jobs is always crossed


@pytest.mark.asyncio
async def test_complete_marks_done_and_clears_due(client):
    r = await client.post("/api/v1/printers", json={
        "name": "P2", "printer_type": "elegoo_centauri",
        "connection_config": {"ip_address": "10.0.0.6"},
    })
    printer_id = r.json()["id"]

    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Wash plate", "scope": "general",
        "triggers": [{"trigger_type": "job_count", "amount": 5, "unit": None}],
    })
    item_id = r.json()["id"]

    r = await client.post(f"/api/v1/maintenance/printers/{printer_id}/items/{item_id}/complete")
    assert r.status_code == 200
    assert r.json()["printer_id"] == printer_id

    r = await client.get("/api/v1/maintenance/status")
    row = next(row for row in r.json() if row["printer_id"] == printer_id and row["item_id"] == item_id)
    assert row["due"] is False


@pytest.mark.asyncio
async def test_complete_missing_printer_404(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Wash plate", "scope": "general",
        "triggers": [{"trigger_type": "job_count", "amount": 5, "unit": None}],
    })
    item_id = r.json()["id"]
    r = await client.post(f"/api/v1/maintenance/printers/999/items/{item_id}/complete")
    assert r.status_code == 404


async def _printer(client, ip="10.0.0.9"):
    r = await client.post("/api/v1/printers", json={
        "name": "P9", "printer_type": "elegoo_centauri", "connection_config": {"ip_address": ip}})
    return r.json()["id"]


@pytest.mark.asyncio
async def test_can_hold_and_hold_after_round_trip(client):
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Lube rails", "scope": "general", "can_hold": True,
        "triggers": [{"trigger_type": "job_time", "amount": 100, "unit": None, "hold_after": 20}]})
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["can_hold"] is True and item["triggers"][0]["hold_after"] == 20
    r = await client.patch(f"/api/v1/maintenance/items/{item['id']}", json={"can_hold": False})
    assert r.json()["can_hold"] is False
    r = await client.put(f"/api/v1/maintenance/items/{item['id']}/triggers",
                         json={"triggers": [{"trigger_type": "job_count", "amount": 5, "hold_after": 2}]})
    assert r.json()["triggers"][0]["hold_after"] == 2
    r = await client.put(f"/api/v1/maintenance/items/{item['id']}/triggers",
                         json={"triggers": [{"trigger_type": "job_count", "amount": 5, "hold_after": -1}]})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_status_reports_hold_snooze_and_done_history(client):
    printer_id = await _printer(client)
    r = await client.post("/api/v1/maintenance/items", json={
        "name": "Wash plate", "scope": "general", "can_hold": True,
        "triggers": [{"trigger_type": "job_count", "amount": 0}]})
    item_id = r.json()["id"]

    row = next(x for x in (await client.get("/api/v1/maintenance/status")).json() if x["printer_id"] == printer_id)
    assert row["held"] is True and row["hold_reason"] == "Maintenance overdue: Wash plate (due now)"
    fleet = next(p for p in (await client.get("/api/v1/fleet")).json() if p["id"] == printer_id)
    assert fleet["holds"] == ["Maintenance overdue: Wash plate (due now)"]

    r = await client.post(f"/api/v1/maintenance/printers/{printer_id}/items/{item_id}/snooze", json={"hours": 2})
    assert r.status_code == 200 and r.json()["snoozed_until"]
    row = next(x for x in (await client.get("/api/v1/maintenance/status")).json() if x["printer_id"] == printer_id)
    assert row["held"] is False and row["snoozed_until"] and row["hold_reason"]
    assert next(p for p in (await client.get("/api/v1/fleet")).json() if p["id"] == printer_id)["holds"] == []
    assert (await client.post(f"/api/v1/maintenance/printers/{printer_id}/items/{item_id}/snooze",
                              json={"hours": 0})).status_code == 422

    r = await client.post(f"/api/v1/maintenance/printers/{printer_id}/items/{item_id}/complete", json={"note": "IPA wipe"})
    assert r.status_code == 200
    await client.post(f"/api/v1/maintenance/printers/{printer_id}/items/{item_id}/complete")
    hist = (await client.get(f"/api/v1/maintenance/printers/{printer_id}/history?item_id={item_id}")).json()
    assert [h["note"] for h in hist] == [None, "IPA wipe"]           # newest first
    assert hist[0]["item_name"] == "Wash plate" and hist[0]["job_count"] == 0
    assert (await client.get("/api/v1/maintenance/printers/999/history")).status_code == 404
