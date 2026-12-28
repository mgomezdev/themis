"""The job, queue and slicer-send response models must pass through every state a job can be in (type-safety R3).

A job is built from nullable columns and many optional pieces (no printer, no estimate, no position once cancelled; a plate or file
that is gone; a target or printer config with no overrides; a send of either kind), so each model is round-tripped from the
sparsest dict the route can return, and the routes are driven through a queued and a cancelled job."""
from app.api.schemas.jobs import (
    JobDetailsOut, JobOut, JobResultsOut, OverrideCheckOut, QueueJobOut, SlicerSendOut,
)

_JOB = {
    "id": 1, "name": None, "uploaded_file_id": 2, "plate_number": 1, "project_plate_number": None, "project_plate_count": None, "order_id": None, "project_id": None, "assigned_printer_id": None,
    "queue_position": None, "status": "cancelled", "overrides": None, "min_bed_mm": None, "printer_preference": None,
    "source_app": None, "send_id": None, "outcome": None, "project_item_quantities": None, "created_at": "t", "updated_at": "t",
    "completed_at": None, "actual_filament_grams": None, "actual_seconds": None, "printed_seconds": None, "actual_filament_breakdown": None,
    "deduction_skipped": None, "deduction_note": None, "estimate_status": None, "estimate_seconds": None,
    "estimate_filament_grams": None, "estimate_filament_breakdown": None, "estimate_preset_label": None, "filament_cost": None,
    "not_before": None, "save_slice": False, "save_slice_name": None, "allow_cached_slice": False, "sliced_version_id": None,
    "slice_cache_info": None, "slice_warnings": None, "hold_on_warning": None, "warning_held": False, "plate_closeout": None, "print_record": None, "customer_id": None,
}


def _round_trip(model, data):
    return model.model_validate(data).model_dump(mode="json", exclude_unset=True, by_alias=True)


def test_job_with_nothing_assigned_estimated_or_positioned_round_trips():
    assert _round_trip(JobOut, _JOB) == _JOB


def test_job_numbers_keep_their_python_type():
    job = {**_JOB, "queue_position": 3, "estimate_filament_grams": 1, "filament_cost": 2.0, "actual_seconds": 90.5}
    out = _round_trip(JobOut, job)
    assert [type(out[k]) for k in ("queue_position", "estimate_filament_grams", "filament_cost", "actual_seconds")] == [int, int, float, float]


def test_details_of_a_job_with_no_file_plate_printer_or_overrides_round_trip():
    details = {**_JOB, "block_reason": None, "unmatched_filaments": {}, "file": None, "plate": None, "printer_configs": [],
               "model_targets": [{"model_uuid": None, "model_label": "Any printer", "print_profile": "", "filament_profile": None,
                                  "filament_manufacturer": None, "filament_type": None, "filament_subtype": None,
                                  "filament_color": None, "filament_map": None}],
               "assigned_printer": None, "filament_grams_live": None, "estimated_seconds_live": None}
    assert _round_trip(JobDetailsOut, details) == details       # a target without `overrides` stays without it


def test_a_printer_config_keeps_overrides_only_when_it_has_them():
    config = {"printer_id": 4, "printer_name": "Printer 4", "printer_type": "unknown", "print_profile": "0.20mm",
              "filament_profile": None, "filament_manufacturer": None, "filament_type": None, "filament_subtype": None,
              "filament_color": None, "tool_index": None, "filament_map": None, "slice_failed": False, "slice_error": None,
              "filament_match": {"eligible": True, "slots": [], "reasons": []}, "from_model_target": False,
              "low_stock_warning": None}
    base = {**_JOB, "block_reason": None, "unmatched_filaments": {}, "file": None, "plate": None, "model_targets": [],
            "assigned_printer": None, "filament_grams_live": None, "estimated_seconds_live": None}
    without = {**base, "printer_configs": [config]}
    with_overrides = {**base, "printer_configs": [{**config, "overrides": {"sparse_infill_density": "20%"}}]}
    assert _round_trip(JobDetailsOut, without) == without
    assert _round_trip(JobDetailsOut, with_overrides) == with_overrides


def test_queue_entry_without_a_printer_or_warning_round_trips():
    entry = {"id": 1, "name": "Hooks", "uploaded_file_id": 2, "plate_number": 1, "project_plate_number": None, "project_plate_count": None, "order_id": None, "project_id": 4, "assigned_printer_id": None,
             "queue_position": 1.0, "status": "queued", "block_reason": None, "created_at": "t", "updated_at": "t",
             "estimate_status": "done", "estimate_seconds": 5400, "estimate_filament_grams": 12.5, "not_before": "2030-01-01T09:00:00+00:00",
             "save_slice": False, "save_slice_name": None, "allow_cached_slice": False, "sliced_version_id": None,
             "slice_cache_info": None, "pool_group_id": 7, "materials": [], "eligible_printers": [], "model_targets": [],
             "low_stock_warning": None}
    assert _round_trip(QueueJobOut, entry) == entry


def test_override_check_error_key_is_absent_unless_the_check_failed():
    ok = {"has_findings": False, "setting_changes": [], "slot_warning": None, "has_embedded_settings": False}
    failed = {**ok, "has_embedded_settings": True, "error": "Override check requires Laminus sidecar"}
    changed = {**ok, "has_findings": True, "setting_changes": [{"key": "k", "from": "1", "to": "2"}]}
    assert _round_trip(OverrideCheckOut, ok) == ok
    assert _round_trip(OverrideCheckOut, failed) == failed
    assert _round_trip(OverrideCheckOut, changed) == changed            # `from` is the key on the wire


def test_job_results_error_key_is_absent_unless_a_repack_failed():
    ok = {"ok": True, "requeued_job_ids": [], "held": []}
    held = {"ok": True, "requeued_job_ids": [3], "held": [{"project_item_id": 1, "quantity": 2}], "requeue_errors": ["no builder"]}
    assert _round_trip(JobResultsOut, ok) == ok
    assert _round_trip(JobResultsOut, held) == held


def test_slicer_send_round_trips_for_each_kind_and_for_an_empty_record():
    job = {"send_id": "s", "source_app": "orcaslicer", "created": {"job_id": 1, "file_id": 2, "item_ids": []},
           "can_update": True, "status": "queued"}
    project = {"send_id": "s", "source_app": "orcaslicer", "created": {"project_id": 1, "group_id": 2, "item_ids": [3], "job_ids": [4]},
               "can_update": False, "status": None}
    empty = {"send_id": "s", "source_app": "orcaslicer", "created": {}, "can_update": False, "status": "deleted"}
    legacy = {**empty, "created": {"job_id": 1, "future_key": "kept"}}
    for body in (job, project, empty, legacy):
        assert _round_trip(SlicerSendOut, body) == body


async def test_every_job_route_serves_a_queued_and_a_cancelled_job(client, create_job):
    queued = await create_job()
    cancelled = await create_job()
    assert (await client.post(f"/api/v1/jobs/{cancelled}/cancel")).status_code == 200

    jobs = {j["id"]: j for j in (await client.get("/api/v1/jobs")).json()}
    assert jobs[queued]["status"] == "queued" and jobs[queued]["eligible_printers"]
    assert jobs[cancelled]["status"] == "cancelled" and jobs[cancelled]["queue_position"] is None
    assert jobs[cancelled]["assigned_printer_id"] is None

    one = (await client.get(f"/api/v1/jobs/{cancelled}")).json()
    assert one["completed_at"] is not None and one["estimate_status"] is None
    details = (await client.get(f"/api/v1/jobs/{cancelled}/details")).json()
    assert details["assigned_printer"] is None and details["plate"] is not None
    assert all("overrides" not in c for c in details["printer_configs"])         # absent, not null, when the config has none
    history = (await client.get("/api/v1/jobs/history")).json()
    assert [h["id"] for h in history] == [cancelled] and history[0]["printer_name"] is None
    assert [q["id"] for q in (await client.get("/api/v1/queue")).json()] == [queued]
