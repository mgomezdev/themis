"""The Literal response fields read from a DB column (type-safety X5 review): each family is written through its real write path with
every value the column can legally hold, then read back through the list route. A value outside the response model's set would make
the route a 500, so these tests are the guard that the column's writers stay inside the set.

Evidence per column (no CHECK constraint exists, so it is the writers that restrict it): projects/orders `payment_status` and `stage`,
payments `method`, item `kind`/`pack_rule`, maintenance `scope`/`trigger_type` are validated at the route and default inside the set
in every migration; pending-write `source`/`status`, eligibility `source` and installed-plugin `status` are written only by Themis code."""
import io
import zipfile

import pytest

from app.models import FileMachineEligibility, InstalledPlugin, UploadedFile
from app.services.inventory import outbox
from tests.conftest import slice_info_xml

STAGES = ("draft", "planning", "queued")
PAYMENT_STATUSES = ("unpaid", "partial", "paid")
METHODS = ("cash", "card", "bank_transfer", "check", "other")


def _two_plate_3mf() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("Metadata/slice_info.config", date_time=(2026, 1, 1, 0, 0, 0)), slice_info_xml([(1, 60, 5.0), (2, 60, 5.0)]))
        for n in (1, 2):
            zf.writestr(zipfile.ZipInfo(f"Metadata/plate_{n}.png", date_time=(2026, 1, 1, 0, 0, 0)), b"\x89PNG")
    return buf.getvalue()


async def test_projects_with_every_stage_payment_status_item_kind_and_rule_list_without_error(client, upload_3mf):
    stl = await upload_3mf(filename="a.stl", data=b"solid a\nendsolid\n")
    kit = await upload_3mf(filename="kit.3mf", data=_two_plate_3mf())
    gcode = await upload_3mf(filename="part.gcode", data=b"; estimated printing time (normal mode) = 1m 0s\nG28\n")
    for stage in STAGES:
        for status in PAYMENT_STATUSES:
            r = await client.post("/api/v1/projects", json={"name": f"{stage}-{status}", "stage": stage, "payment_status": status})
            assert r.status_code == 201, r.text
    pid = (await client.post("/api/v1/projects", json={"name": "items"})).json()["id"]
    adds = [{"file_id": stl}, {"file_id": kit, "pack_rule": "solo"}, {"file_id": kit, "pack_rule": "together"},
            {"file_id": kit, "kind": "3mf_plate", "source_ref": "2", "pack_rule": "locked"},
            {"file_id": kit, "kind": "3mf_object", "source_ref": "1", "pack_rule": "split"}, {"file_id": gcode}]
    for body in adds:
        r = await client.post(f"/api/v1/projects/{pid}/items", json=body)
        assert r.status_code in (200, 201, 422), r.text            # 422: a rule the kind does not allow, rejected before it is stored
    listed = await client.get("/api/v1/projects")
    assert listed.status_code == 200
    assert {(p["stage"], p["payment_status"]) for p in listed.json() if "-" in p["name"]} == {(s, p) for s in STAGES for p in PAYMENT_STATUSES}
    detail = await client.get(f"/api/v1/projects/{pid}")
    assert detail.status_code == 200
    assert {i["kind"] for i in detail.json()["items"]} >= {"stl", "3mf_plate", "gcode"}


async def test_orders_and_payments_with_every_status_and_method_list_without_error(client):
    for status in PAYMENT_STATUSES:
        r = await client.post("/api/v1/orders", json={"order_type": "internal", "customer": "", "title": status, "payment_status": status})
        assert r.status_code in (200, 201), r.text
    orders = await client.get("/api/v1/orders")
    assert orders.status_code == 200
    assert {o["payment_status"] for o in orders.json()} == set(PAYMENT_STATUSES)
    pid = (await client.post("/api/v1/projects", json={"name": "P", "price": 1000})).json()["id"]
    for method in METHODS:
        r = await client.post(f"/api/v1/projects/{pid}/payments", json={"amount": 1, "method": method})
        assert r.status_code in (200, 201), r.text
    paid = await client.get(f"/api/v1/projects/{pid}/payments")
    assert paid.status_code == 200
    assert {p["method"] for p in paid.json()} == set(METHODS)


async def test_maintenance_items_with_every_scope_and_trigger_type_list_without_error(client):
    triggers = [{"trigger_type": t, "amount": 1, "unit": "days" if t == "calendar" else None} for t in ("calendar", "job_time", "job_count")]
    assert (await client.post("/api/v1/maintenance/items", json={"name": "g", "scope": "general", "triggers": triggers})).status_code == 201
    assert (await client.post("/api/v1/maintenance/items", json={"name": "m", "scope": "model", "machine_vendor": "v", "machine_model": "m",
                                                                  "triggers": triggers})).status_code == 201
    listed = await client.get("/api/v1/maintenance/items")
    assert listed.status_code == 200
    assert {i["scope"] for i in listed.json()} == {"general", "model"}
    assert {t["trigger_type"] for i in listed.json() for t in i["triggers"]} == {"calendar", "job_time", "job_count"}


async def test_every_pending_write_status_and_source_reads_back(client, session_factory):
    async with session_factory() as s:
        for source in ("queue", "manual_complete"):
            for status in ("pending", "conflict", "applied", "superseded", "discarded"):
                row = outbox.enqueue(s, "spoolman", f"ref-{source}-{status}", 10.0, job_id=None, printer_id=None, source=source)
                row.status = status
        await s.commit()
    r = await client.get("/api/v1/inventory/pending-writes")
    assert r.status_code == 200
    assert {(w["source"], w["status"]) for w in r.json()["items"]} == {(src, st) for src in ("queue", "manual_complete") for st in ("pending", "conflict")}


async def test_every_eligibility_source_reads_back(client, session_factory):
    uuids = [m["id"] for m in (await client.get("/api/v1/printer-models")).json()][:4]
    assert len(uuids) == 4
    async with session_factory() as s:
        f = UploadedFile(original_filename="a.gcode", stored_path="/a", plates=[], uploaded_at="2026-01-01T00:00:00")
        s.add(f)
        await s.flush()
        for i, source in enumerate(("manual", "target", "equivalent", "backfill")):
            s.add(FileMachineEligibility(file_id=f.id, model_uuid=uuids[i], source=source))
        await s.commit()
        fid = f.id
    r = await client.get(f"/api/v1/files/{fid}/eligibility")
    assert r.status_code == 200, r.text
    assert {m["source"] for m in r.json()["models"]} == {"manual", "target", "equivalent", "backfill"}


@pytest.mark.parametrize("status", ["pending_restart", "active", "error", "pending_removal"])
async def test_every_installed_plugin_status_lists(client, session_factory, status):
    async with session_factory() as s:
        s.add(InstalledPlugin(plugin_id="ghost_plugin", version="1.0.0", name="Ghost", source="upload", archive_sha256="a" * 64,
                              installed_at="2026-01-01T00:00:00", status=status))
        await s.commit()
    r = await client.get("/api/v1/plugins")
    assert r.status_code == 200, r.text
    ghost = next(p for p in r.json()["plugins"] if p["id"] == "ghost_plugin")
    assert ghost["install"]["status"] == status
