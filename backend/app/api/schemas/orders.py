"""Responses of `/api/v1/orders` (orders.py). `_to_dict` builds an order; `jobs` is present only on the single-order routes (create,
get, patch), so it defaults to `None` and those routes use `response_model_exclude_unset=True`. An order's `parts` are stored JSON
(older rows may lack keys a newer one has), so they stay free-form objects."""
from __future__ import annotations

from ...enums import JobStatus
from .common import ApiModel, JsonObject, Number
from .literals import OrderStatus, OrderType, PaymentStatus
from ...ids import FileId, JobId, OrderId


class OrderJobOut(ApiModel):
    id: JobId
    name: str | None
    status: JobStatus
    plate_number: int
    project_plate_number: int | None
    project_plate_count: int | None
    uploaded_file_id: FileId
    queue_position: Number | None


class OrderOut(ApiModel):
    id: OrderId
    order_type: OrderType
    customer: str
    title: str
    due_date: str | None
    notes: str | None
    on_hold: bool
    parts: list[JsonObject]
    amount_paid: Number | None
    payment_status: PaymentStatus
    filament_cost_total: Number | None
    status: OrderStatus
    progress: Number
    job_count: int
    created_at: str
    updated_at: str
    jobs: list[OrderJobOut] | None = None
