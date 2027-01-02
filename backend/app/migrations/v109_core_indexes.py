"""v109: indexes on the columns the queue, project, library and customer pages filter and join on, and a case-insensitive unique
index on customer emails."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 109
name = "core_indexes"
indexes_only = True     # adds no table or column (tests/test_migrations.py skips it when it looks for a schema rollback)

INDEXES = (
    ("ix_jobs_status_queue_position", "jobs", "status, queue_position"),
    ("ix_jobs_project_id", "jobs", "project_id"),
    ("ix_jobs_order_id", "jobs", "order_id"),
    ("ix_jobs_uploaded_file_id", "jobs", "uploaded_file_id"),
    ("ix_jobs_assigned_printer_id", "jobs", "assigned_printer_id"),
    ("ix_job_printer_configs_printer_id", "job_printer_configs", "printer_id"),
    ("ix_gcode_files_job_printer", "gcode_files", "job_id, printer_id"),
    ("ix_project_items_project_id", "project_items", "project_id"),
    ("ix_project_items_file_id", "project_items", "file_id"),
    ("ix_project_links_project_id", "project_links", "project_id"),
    ("ix_project_parts_project_id", "project_parts", "project_id"),
    ("ix_job_item_failures_job_id", "job_item_failures", "job_id"),
    ("ix_job_item_failures_project_item_id", "job_item_failures", "project_item_id"),
    ("ix_uploaded_files_folder", "uploaded_files", "folder"),
    ("ix_uploaded_files_content_hash", "uploaded_files", "content_hash"),
    ("ix_file_tags_tag_id", "file_tags", "tag_id"),
    ("ix_inventory_pending_writes_job", "inventory_pending_writes", "status, job_id"),
    ("ix_projects_customer_id", "projects", "customer_id"),
    ("ix_api_keys_customer_id", "api_keys", "customer_id"),
)
EMAIL_INDEX = "ux_customers_email_lower"


async def up(conn: AsyncConnection) -> None:
    for index, table, columns in INDEXES:
        await conn.execute(text(f"CREATE INDEX IF NOT EXISTS {index} ON {table} ({columns})"))
    # Two emails that differ only in case (saved before they were compared without it): nobody's row may be changed for them, so
    # that install gets the index without the constraint.
    clash = (await conn.execute(text(
        "SELECT 1 FROM customers WHERE email IS NOT NULL GROUP BY lower(email) HAVING COUNT(*) > 1 LIMIT 1"))).first()
    await conn.execute(text(f"CREATE {'' if clash else 'UNIQUE '}INDEX IF NOT EXISTS {EMAIL_INDEX} ON customers (lower(email))"))


async def down(conn: AsyncConnection) -> None:
    for index in (*(i[0] for i in INDEXES), EMAIL_INDEX):
        await conn.execute(text(f"DROP INDEX IF EXISTS {index}"))
