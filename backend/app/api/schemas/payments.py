"""Responses of `/api/v1/projects/{id}/payments`, `/api/v1/projects/{id}/labor` and the customer payment history
(payments.py, labor.py, customers.py).

`services.payments.payment_dict` builds a payment; it adds `project_name` only for the cross-project history, so that key defaults to
`None` and the payment routes use `response_model_exclude_unset=True`."""
from __future__ import annotations

from .common import ApiModel, Number
from .literals import PaymentMethod
from ...ids import PaymentId, ProjectId


class PaymentOut(ApiModel):
    id: PaymentId
    project_id: ProjectId
    amount: Number
    received_on: str
    method: PaymentMethod
    note: str | None
    created_at: str
    project_name: str | None = None


class LaborOut(ApiModel):
    id: int
    project_id: ProjectId
    minutes: int
    logged_on: str
    note: str | None
    created_at: str
