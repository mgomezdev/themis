"""A project's plates: how many copies of each item are on them, and which plate of the project each job is.
Both are read from the job rows, so a removed job stops counting at once."""
from __future__ import annotations

import json
from collections.abc import Sequence

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..enums import JobStatus
from ..models import Job


def under_way() -> ColumnElement[bool]:
    """Plates being printed, or printed and waiting for their results."""
    return Job.status.in_((JobStatus.SLICING, JobStatus.UPLOADING, JobStatus.PRINTING, JobStatus.PAUSED)) \
        | ((Job.status == JobStatus.COMPLETE) & Job.outcome.is_(None))


def waiting() -> ColumnElement[bool]:
    """Plates not started yet: queued, blocked, or sliced and parked until a printer is ready."""
    return Job.status.in_((JobStatus.QUEUED, JobStatus.BLOCKED, JobStatus.SLICED))


async def copies(session: AsyncSession, *where: ColumnElement[bool]) -> dict[int, int]:
    """{item id: copies} on the plates of the matching jobs."""
    out: dict[int, int] = {}
    for raw in (await session.execute(select(Job.project_item_quantities).where(*where))).scalars():
        for key, qty in json.loads(raw or "{}").items():
            out[int(key)] = out.get(int(key), 0) + int(qty)
    return out


async def add_places(session: AsyncSession, jobs: Sequence[Job], dicts: Sequence[dict]) -> None:
    """Fill each job dict's `project_plate_number` / `project_plate_count`: "plate 2 of 3" among the project's jobs that are
    not cancelled, oldest first. Both stay null for a job with no project and for a cancelled one."""
    ids = {j.project_id for j in jobs if j.project_id is not None}
    plates: dict[int, list[int]] = {}
    if ids:
        for job_id, project_id in (await session.execute(select(Job.id, Job.project_id).where(
                Job.project_id.in_(ids), Job.status != JobStatus.CANCELLED).order_by(Job.id))).all():
            plates.setdefault(project_id or 0, []).append(job_id)      # never 0: the query asks for these ids
    places = {job_id: (n, len(of)) for of in plates.values() for n, job_id in enumerate(of, 1)}
    for job, d in zip(jobs, dicts):
        d["project_plate_number"], d["project_plate_count"] = places.get(job.id, (None, None))
