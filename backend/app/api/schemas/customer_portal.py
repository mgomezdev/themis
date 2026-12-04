"""Responses of `/api/v1/customer/projects` (customer_portal.py). UNAUTHENTICATED-adjacent: a customer sees these, so the model is
a whitelist of exactly the keys `_project_dict` returns (no printer, gcode, cost or block-reason internals)."""
from __future__ import annotations

from ...enums import JobStatus
from .common import ApiModel, Number
from .literals import ProjectStage
from ...ids import JobId, ProjectId


class PortalItemOut(ApiModel):
    id: int
    filename: str
    quantity: int


class PortalJobOut(ApiModel):
    id: JobId
    status: JobStatus
    plate_number: int
    created_at: str
    completed_at: str | None
    estimate_seconds: Number | None


class PortalPaymentOut(ApiModel):
    id: int
    received_on: str
    amount: Number
    method: str


class PortalQuoteOut(ApiModel):
    price: Number
    paid: Number
    balance: Number
    accepted_at: str | None
    payments: list[PortalPaymentOut]


class PortalProjectOut(ApiModel):
    """`quote` is null until staff make the price visible."""
    id: ProjectId
    name: str
    notes: str | None
    stage: ProjectStage
    due_date: str | None
    created_at: str
    updated_at: str
    items: list[PortalItemOut]
    jobs: list[PortalJobOut]
    jobs_total: int
    jobs_complete: int
    quote: PortalQuoteOut | None
