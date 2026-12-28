"""The project response models must pass through every state a project can be in (type-safety R4).

A project may have no items, links, parts, customer, price, jobs or costs; a group has no targets or printer preference, or is a pool;
a generate group entry carries only the keys that apply to it. Each model is round-tripped from the sparsest dict its route can
return (serialised the way the routes do: `exclude_unset`), and the routes are driven through a bare project and its groups."""
from app.api.schemas.common import DeletedOut
from app.api.schemas.projects import (
    FailureOut, GenerateOut, GroupOut, HeldResolvedOut, ProjectItemOut, ProjectJobOut, ProjectOut, ReviewOut,
)

_PROJECT = {
    "id": 1, "name": "P", "customer": "", "order_type": "internal", "on_hold": False, "hold_on_warning": True, "due_date": None, "notes": None,
    "result_file_id": None, "source_app": None, "source_user": None, "source_layout_id": None, "external_ref": None,
    "amount_paid": None, "price": None, "payment_status": "unpaid", "price_visible": False, "quote_accepted_at": None,
    "stage": "draft", "customer_id": None, "customer_name": None, "created_at": "t", "updated_at": "t",
    "items": [], "links": [], "parts": [],
    "costs": {"filament": 0, "machine": 0.0, "labour": 0.0, "parts": 0.0, "machine_hours": 0.0, "labour_hours": 0.0, "total": 0.0},
    "jobs_total": 0, "jobs_complete": 0, "estimate_filament_grams_total": None, "estimate_seconds_total": None,
    "estimate_filament_grams_remaining": None, "estimate_seconds_remaining": None, "actual_filament_grams": None,
    "actual_seconds": None, "sliced_unprinted_filament_grams": None, "sliced_unprinted_seconds": None, "filament_cost_total": None,
    "items_total": 0, "items_complete": 0, "items_failed": 0, "items_held": 0, "items_percent": None,
}
_GROUP = {
    "id": 1, "project_id": 1, "name": "Default Group", "sort_order": 0, "is_default": True, "strategy": "fixed",
    "envelope_x": None, "envelope_y": None, "mix_colours": False, "targets": [], "max_parts": None, "overrides": None,
    "pool": None, "pool_warning": None, "pool_waiting": None,
}


def _round_trip(model, data):
    return model.model_validate(data).model_dump(mode="json", exclude_unset=True, by_alias=True)


def test_a_bare_project_round_trips():
    assert _round_trip(ProjectOut, _PROJECT) == _PROJECT


def test_project_numbers_keep_their_python_type():
    body = {**_PROJECT, "price": 5, "amount_paid": 2.5, "estimate_seconds_total": 90, "actual_filament_grams": 1.5}
    out = _round_trip(ProjectOut, body)
    assert [type(out[k]) for k in ("price", "amount_paid", "estimate_seconds_total", "actual_filament_grams")] == [int, float, int, float]
    assert type(out["costs"]["filament"]) is int and type(out["costs"]["machine"]) is float


def test_an_item_with_no_ask_group_or_source_round_trips():
    item = {"id": 1, "project_id": 1, "file_id": 2, "file_name": "a.stl", "quantity": 1, "quantity_completed": 0, "quantity_failed": 0, "quantity_in_progress": 0,
            "filament_manufacturer": None, "filament_type": None, "filament_subtype": None, "filament_color": None, "sort_order": 0,
            "group_id": None, "quantity_held": 0, "kind": "stl", "source_ref": None, "pack_rule": "split", "min_bed_mm": None,
            "source_app": None, "send_id": None, "library_part_id": None, "part_name": None}
    assert _round_trip(ProjectItemOut, item) == item


def test_a_project_job_with_no_file_printer_or_position_round_trips():
    job = {"id": 1, "plate_number": 1, "project_plate_number": None, "project_plate_count": None, "status": "cancelled", "queue_position": None, "assigned_printer_id": None,
           "block_reason": None, "outcome": None, "created_at": "t", "updated_at": "t", "completed_at": None, "file_name": None,
           "total_parts": 0, "name": None}
    assert _round_trip(ProjectJobOut, job) == job


def test_a_group_keeps_target_overrides_and_printer_preference_only_when_it_has_them():
    bare = {**_GROUP, "targets": [{"target_key": "any", "process_profile": ""}]}
    full = {**_GROUP, "strategy": "pool", "printer_preference": {"mode": "none"},
            "targets": [{"target_key": "3", "process_profile": "0.2", "overrides": {"layer_height": "0.12"},
                         "filament_profile": "PLA", "filament_map": [{"filament_type": "PLA"}]}],
            "pool": {"done": 0, "printing": 1, "left": 2}, "pool_warning": "stuck", "pool_waiting": 0}
    assert _round_trip(GroupOut, _GROUP) == _GROUP                # no `printer_preference` key
    assert _round_trip(GroupOut, bare) == bare                    # a target with no overrides / profile / map stays bare
    assert _round_trip(GroupOut, full) == full


def test_generate_group_entries_carry_only_the_keys_that_apply():
    body = {"project_id": 1, "jobs": [], "files": [], "eligible_printer_ids": [], "pack_bed_x": 256.0, "pack_bed_y": 256.0,
            "groups": [{"id": 1, "pool": True, "pool_parts": 4}, {"id": 2, "pool": True, "pool_parts": 0, "warning": "w"},
                       {"id": 3, "pack_bed_x": 200.0, "pack_bed_y": 220.0},
                       {"id": 4, "pack_bed_x": 256.0, "pack_bed_y": 256.0, "warning": "none can take", "pool_parts": 1}]}
    assert _round_trip(GenerateOut, body) == body


def test_generate_job_and_file_round_trip():
    body = {"project_id": 1, "eligible_printer_ids": [3], "pack_bed_x": 1, "pack_bed_y": 2.5, "groups": [],
            "jobs": [{"id": 1, "group_id": 2, "uploaded_file_id": 3, "plate_number": 1, "queue_position": 1.0, "status": "queued"}],
            "files": [{"id": 3, "original_filename": "p.3mf", "folder": "/packs/1", "plate_count": 1, "pack_reused": False,
                       "cached_plates": 0}]}
    out = _round_trip(GenerateOut, body)
    assert out == body and type(out["pack_bed_x"]) is int


def test_review_failure_held_and_deleted_round_trip():
    review = {"checks": [{"level": "error", "tab": "details", "message": "m", "group_id": None, "item_id": None},
                         {"level": "ok", "tab": "items", "message": "m", "group_id": 1, "item_id": 2}], "open": 1}
    failure = {"id": 1, "project_item_id": 2, "file_name": None, "job_id": 3, "printer_id": None, "printer_name": None,
               "quantity_failed": 1, "created_at": None, "resolution": None, "moved_to_project_id": None, "snapshot": False}
    assert _round_trip(ReviewOut, review) == review
    assert _round_trip(ReviewOut, {"checks": [], "open": 0}) == {"checks": [], "open": 0}
    assert _round_trip(FailureOut, failure) == failure
    assert _round_trip(HeldResolvedOut, {"requeued_job_ids": []}) == {"requeued_job_ids": []}
    assert _round_trip(DeletedOut, {"deleted": 4}) == {"deleted": 4}


async def test_a_bare_project_and_its_groups_are_served_by_every_read_route(client, create_printer):
    pid = (await client.post("/api/v1/projects", json={"name": "Bare"})).json()["id"]
    one = (await client.get(f"/api/v1/projects/{pid}")).json()
    assert one["items"] == one["links"] == one["parts"] == [] and one["price"] is None and one["customer_name"] is None
    assert one["costs"]["total"] == 0 and one["estimate_seconds_total"] is None
    assert [p["id"] for p in (await client.get("/api/v1/projects")).json()] == [pid]
    assert (await client.get(f"/api/v1/projects/{pid}/jobs")).json() == []
    assert (await client.get(f"/api/v1/projects/{pid}/failures")).json() == []
    assert (await client.get(f"/api/v1/projects/{pid}/review")).json()["open"] == 1         # no items
    groups = (await client.get(f"/api/v1/projects/{pid}/groups")).json()
    assert len(groups) == 1 and groups[0]["targets"] == [] and "printer_preference" not in groups[0]
    assert groups[0]["strategy"] == "pool" and groups[0]["pool"] == {"done": 0, "printing": 0, "left": 0}

    printer = await create_printer()
    gid = groups[0]["id"]
    patched = (await client.patch(f"/api/v1/projects/{pid}/groups/{gid}", json={"targets": [{"target_key": str(printer)}]})).json()
    assert patched["targets"] == [{"target_key": str(printer), "process_profile": ""}]        # no overrides / profile / map keys
    patched = (await client.patch(f"/api/v1/projects/{pid}/groups/{gid}", json={"strategy": "fixed"})).json()
    assert patched["pool"] is None and patched["pool_warning"] is None                        # null, not absent, for a fixed group
    new = (await client.post(f"/api/v1/projects/{pid}/groups", json={"name": "B"})).json()
    ordered = (await client.put(f"/api/v1/projects/{pid}/groups/order", json={"group_ids": [new["id"], gid]})).json()
    assert [g["id"] for g in ordered] == [new["id"], gid]

    assert (await client.delete(f"/api/v1/projects/{pid}")).json() == {"deleted": pid}
