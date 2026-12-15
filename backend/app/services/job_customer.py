"""Which customer a job belongs to (BIZ-423 §4).

A project job takes its project's customer; a job without a project keeps the customer staff picked (or none). `jobs.customer_id` holds
the result so the customer page can list a customer's jobs, past ones included, with one query. Every write path that sets or changes a
job's project, or a project's customer, calls one of these so the column never drifts from the project."""
from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ..ids import CustomerId, ProjectId
from ..models import Job, Project


async def for_project(session: AsyncSession, project_id: ProjectId | None) -> CustomerId | None:
    """The customer a job linked to `project_id` takes (None for no project, or a project without a customer)."""
    if project_id is None:
        return None
    project = await session.get(Project, project_id)
    return project.customer_id if project is not None else None


async def sync_project(session: AsyncSession, project_id: ProjectId, customer_id: CustomerId | None) -> None:
    """A project's customer changed: every job of the project follows it, finished ones included."""
    await session.execute(update(Job).where(Job.project_id == project_id).values(customer_id=customer_id))
