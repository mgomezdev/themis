"""v100: a job names its customer, and keeps a frozen record of what it printed (BIZ-423).

* `jobs.customer_id`: the project's customer for a project job, or the one staff picked for a standalone job. Backfilled from the
  project for existing project jobs. Plain integer, no FK (as `printed_on_printer_id`): `delete_customer` nulls it.
* `jobs.print_record`: JSON written once, when the job is sent to a printer (`services/print_record.py`); never updated after.
* `gcode_files.slicer`: what sliced the artifact (provider, slicer name and version), recorded on every slice."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

version = 100
name = "job_customer_and_print_record"


async def _cols(conn: AsyncConnection) -> set[str]:
    return {r[1] for r in (await conn.execute(text("PRAGMA table_info(jobs)"))).fetchall()}


async def up(conn: AsyncConnection) -> None:
    cols = await _cols(conn)
    if "customer_id" not in cols:
        await conn.execute(text("ALTER TABLE jobs ADD COLUMN customer_id INTEGER"))
        await conn.execute(text(
            "UPDATE jobs SET customer_id = (SELECT p.customer_id FROM projects p WHERE p.id = jobs.project_id) "
            "WHERE project_id IS NOT NULL"
        ))
    if "print_record" not in cols:
        await conn.execute(text("ALTER TABLE jobs ADD COLUMN print_record JSON"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_jobs_customer_id ON jobs (customer_id)"))
    if "slicer" not in {r[1] for r in (await conn.execute(text("PRAGMA table_info(gcode_files)"))).fetchall()}:
        await conn.execute(text("ALTER TABLE gcode_files ADD COLUMN slicer JSON"))


async def down(conn: AsyncConnection) -> None:
    if "slicer" in {r[1] for r in (await conn.execute(text("PRAGMA table_info(gcode_files)"))).fetchall()}:
        await conn.execute(text("ALTER TABLE gcode_files DROP COLUMN slicer"))
    await conn.execute(text("DROP INDEX IF EXISTS ix_jobs_customer_id"))
    cols = await _cols(conn)
    if "print_record" in cols:
        await conn.execute(text("ALTER TABLE jobs DROP COLUMN print_record"))
    if "customer_id" in cols:
        await conn.execute(text("ALTER TABLE jobs DROP COLUMN customer_id"))
