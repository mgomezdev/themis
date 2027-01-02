"""Versioned migration runner for Themis (Flyway-style)."""
from __future__ import annotations
from types import ModuleType

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from . import v001_initial, v002_project_order_link, v003_webhook_config, v004_gcode_estimates, v005_project_order_merge, v006_project_links, v007_printer_bed_size, v008_job_estimates_and_queue_config, v009_drop_filament_profile_uuid, v010_project_parts, v011_maintenance_tracking, v012_api_keys, v013_filament_any_keyword, v014_api_key_expiration, v015_bootstrap_sentinel, v016_clear_stored_path, v017_notification_config, v018_project_share_token, v019_cost_payment_tracking, v020_spoolman_sync_status, v021_customer_accounts, v022_admin_account, v023_customer_details, v024_project_payments, v025_job_printed_on_printer, v026_spool_low_stock, v027_project_quote, v028_job_costs, v029_job_schedule, v030_printer_alarms, v031_job_model_targets, v032_orders_to_projects, v033_slice_cache, v034_plugin_host, v035_inventory_core, v036_inventory_refs, v037_inventory_deduction, v038_inventory_cache, v039_plugin_install, v040_capability_selections, v041_pending_write_conflict, v042_printer_model_identity, v043_printer_model_registry, v044_file_machine_eligibility, v045_event_outbox, v046_job_maintenance_accrued, v047_project_hooks, v048_notify_channel_plugins, v049_thumbnail_keys, v050_printer_preferred_slicer, v051_slice_cache_provider_keys, v052_model_slicer_profiles, v053_filament_tuple, v054_jobs_autoincrement, v055_job_details, v056_printer_dead_after, v057_printer_slicing_defaults, v058_any_printer_target, v059_project_groups, v060_print_results, v061_project_item_kinds, v062_part_waivers, v063_pools, v064_part_sizes, v065_unmatched_filaments, v066_attempt_inventory, v067_printer_configured, v068_project_group_overrides, v069_job_bed_requirement, v070_target_intent, v071_slicer_sends, v072_printer_slice_overrides, v073_fleet_waiver_thresholds, v074_plate_clear_defaults, v075_library_catalog, v076_library_source_revisions, v077_library_catalog_schedule, v078_sliced_version_provider, v079_model_default_slicer, v080_print_conversion_defaults, v081_printer_ownership, v082_printer_topology, v083_requeue_pending, v084_idempotency_claim_token, v085_plate_closeout, v086_normalize_open_strings, v087_held_parts_moved, v088_timeblocks, v089_availability_schedules, v090_job_planned_printer, v091_file_links, v092_maintenance_holds, v093_printer_holds, v094_power_budget, v095_backup_config, v096_slicer_version_pin, v097_backup_no_credentials, v098_file_link_targets, v099_customer_optional_email, v100_job_customer_and_print_record, v101_job_history, v102_file_parts, v103_part_library, v104_slice_warnings, v105_hold_on_warning, v106_removed_files, v107_job_name, v108_job_printed_seconds, v109_core_indexes

_MIGRATIONS: list[ModuleType] = sorted(      # modules, not one shared type: `down` is optional per migration

    [v001_initial, v002_project_order_link, v003_webhook_config, v004_gcode_estimates, v005_project_order_merge, v006_project_links, v007_printer_bed_size, v008_job_estimates_and_queue_config, v009_drop_filament_profile_uuid, v010_project_parts, v011_maintenance_tracking, v012_api_keys, v013_filament_any_keyword, v014_api_key_expiration, v015_bootstrap_sentinel, v016_clear_stored_path, v017_notification_config, v018_project_share_token, v019_cost_payment_tracking, v020_spoolman_sync_status, v021_customer_accounts, v022_admin_account, v023_customer_details, v024_project_payments, v025_job_printed_on_printer, v026_spool_low_stock, v027_project_quote, v028_job_costs, v029_job_schedule, v030_printer_alarms, v031_job_model_targets, v032_orders_to_projects, v033_slice_cache, v034_plugin_host, v035_inventory_core, v036_inventory_refs, v037_inventory_deduction, v038_inventory_cache, v039_plugin_install, v040_capability_selections, v041_pending_write_conflict, v042_printer_model_identity, v043_printer_model_registry, v044_file_machine_eligibility, v045_event_outbox, v046_job_maintenance_accrued, v047_project_hooks, v048_notify_channel_plugins, v049_thumbnail_keys, v050_printer_preferred_slicer, v051_slice_cache_provider_keys, v052_model_slicer_profiles, v053_filament_tuple, v054_jobs_autoincrement, v055_job_details, v056_printer_dead_after, v057_printer_slicing_defaults, v058_any_printer_target, v059_project_groups, v060_print_results, v061_project_item_kinds, v062_part_waivers, v063_pools, v064_part_sizes, v065_unmatched_filaments, v066_attempt_inventory, v067_printer_configured, v068_project_group_overrides, v069_job_bed_requirement, v070_target_intent, v071_slicer_sends, v072_printer_slice_overrides, v073_fleet_waiver_thresholds, v074_plate_clear_defaults, v075_library_catalog, v076_library_source_revisions, v077_library_catalog_schedule, v078_sliced_version_provider, v079_model_default_slicer, v080_print_conversion_defaults, v081_printer_ownership, v082_printer_topology, v083_requeue_pending, v084_idempotency_claim_token, v085_plate_closeout, v086_normalize_open_strings, v087_held_parts_moved, v088_timeblocks, v089_availability_schedules, v090_job_planned_printer, v091_file_links, v092_maintenance_holds, v093_printer_holds, v094_power_budget, v095_backup_config, v096_slicer_version_pin, v097_backup_no_credentials, v098_file_link_targets, v099_customer_optional_email, v100_job_customer_and_print_record, v101_job_history, v102_file_parts, v103_part_library, v104_slice_warnings, v105_hold_on_warning, v106_removed_files, v107_job_name, v108_job_printed_seconds, v109_core_indexes],
    key=lambda m: m.version,
)

_CREATE_TABLE = """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
    )
"""


async def _applied_versions(conn: AsyncConnection) -> set[int]:
    rows = (await conn.execute(text("SELECT version FROM schema_migrations ORDER BY version"))).fetchall()
    return {r[0] for r in rows}


async def run_migrations(conn: AsyncConnection) -> None:
    await conn.execute(text(_CREATE_TABLE))
    applied = await _applied_versions(conn)
    for m in _MIGRATIONS:
        if m.version in applied:
            continue
        print(f"Applying migration v{m.version}: {m.name}")
        await m.up(conn)
        await conn.execute(
            text("INSERT INTO schema_migrations (version, name) VALUES (:v, :n)"),
            {"v": m.version, "n": m.name},
        )


async def rollback_last(conn: AsyncConnection) -> None:
    await conn.execute(text(_CREATE_TABLE))
    row = (await conn.execute(
        text("SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1")
    )).fetchone()
    if not row:
        print("Nothing to roll back.")
        return
    version = row[0]
    m = next((x for x in _MIGRATIONS if x.version == version), None)
    if not m:
        raise RuntimeError(f"Migration v{version} not found in _MIGRATIONS")
    print(f"Rolling back v{version}: {m.name}")
    await m.down(conn)
    await conn.execute(text("DELETE FROM schema_migrations WHERE version = :v"), {"v": version})
