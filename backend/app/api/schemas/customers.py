"""Responses of `/api/v1/customers` (customers.py): the account, its projects and the financial summary.

`_to_dict` builds the account; the list adds four counters, the detail adds `projects` and `financials`. `_project_summary` can omit
`costs`, but only the detail route returns summaries and it always passes them, so the key is required here."""
from __future__ import annotations

from .common import ApiModel, DeletedOut, Number
from .literals import CustomerProjectStatus, PaymentStatus, ProjectStage
from .projects import ProjectCostsOut
from ...ids import CustomerId, ProjectId


class CustomerOut(ApiModel):
    id: CustomerId
    name: str
    email: str
    enabled: bool
    created_at: str
    phone: str | None
    company: str | None
    notes: str | None
    has_password: bool


class CustomerListItemOut(CustomerOut):
    project_count: int
    active_project_count: int
    outstanding: Number
    last_project_at: str | None


class CustomerProjectOut(ApiModel):
    id: ProjectId
    name: str
    stage: ProjectStage
    on_hold: bool
    due_date: str | None
    created_at: str
    updated_at: str
    jobs_total: int
    jobs_complete: int
    status: CustomerProjectStatus
    price: Number | None
    amount_paid: Number | None
    payment_status: PaymentStatus
    filament_cost_total: Number | None
    costs: ProjectCostsOut
    outstanding: Number


class ExpenseBreakdownOut(ApiModel):
    filament: Number
    machine: Number
    labour: Number
    parts: Number


class FinancialWindowOut(ApiModel):
    project_count: int
    revenue: Number
    expenses: Number
    expense_breakdown: ExpenseBreakdownOut
    profit: Number
    billed: Number
    outstanding: Number


class FinancialsOut(ApiModel):
    """`windows` is keyed by the `FINANCIAL_WINDOWS` names (30d, 60d, 90d, all): not identifiers, so a dict."""
    windows: dict[str, FinancialWindowOut]
    unpriced_unpaid: int


class CustomerDetailOut(CustomerOut):
    projects: list[CustomerProjectOut]
    financials: FinancialsOut


class UnlinkedProjectOut(ApiModel):
    project_id: ProjectId
    project_name: str
    customer_text: str
    created_at: str
    suggested_customer_id: CustomerId | None


class LinkedOut(ApiModel):
    linked: int


class CustomerDeletedOut(DeletedOut):
    projects_unlinked: int
