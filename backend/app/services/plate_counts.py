"""Copies of project items on jobs' plates, read from each job's own plate contents, so a removed job stops counting at once."""
from __future__ import annotations

import json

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
