from __future__ import annotations
import uuid
from datetime import datetime, timezone
from typing import TypeVar

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ._filament_ask import AskFields, FIELDS as ASK_FIELDS
from ...services import plate_counts
from ...auth import require_scope
from ...database import get_session
from ...models import Job, Order, Project
from ...enums import JobStatus
from ...ids import OrderId
from ..schemas.literals import OrderType
from ..schemas.orders import OrderOut

router = APIRouter(prefix="/api/v1/orders", tags=["orders"])

PAYMENT_STATUSES = {"unpaid", "partial", "paid"}

# Customer sales and payments are recorded as projects (they feed customer pages and the financial summary);
# orders are an internal grouping of jobs. Existing customer orders were converted by migration v032.
CUSTOMER_WORK_MESSAGE = "Customer work is recorded as a project, not an order — create a project for this customer"


_PaymentStatus = TypeVar("_PaymentStatus", bound="str | None")


def _validate_payment_status(v: _PaymentStatus) -> _PaymentStatus:
    if v is not None and v not in PAYMENT_STATUSES:
        raise ValueError(f"payment_status must be one of {sorted(PAYMENT_STATUSES)}")
    return v


def _no_new_customer_orders(order_type: str | None) -> None:
    if order_type == "customer":
        raise HTTPException(422, CUSTOMER_WORK_MESSAGE)


class OrderPartIn(AskFields):
    id: str | None = None
    name: str
    qty: int = 1
    material: str = ""
    est_minutes: int = 0


class OrderCreate(BaseModel):
    order_type: OrderType
    customer: str
    title: str
    due_date: str | None = None
    notes: str | None = None
    parts: list[OrderPartIn] = []
    amount_paid: float | None = None
    payment_status: str = "unpaid"

    @field_validator("payment_status")
    @classmethod
    def _valid_payment_status(cls, v: str) -> str:
        return _validate_payment_status(v)


class OrderPatch(BaseModel):
    order_type: OrderType | None = None
    customer: str | None = None
    title: str | None = None
    due_date: str | None = None
    notes: str | None = None
    on_hold: bool | None = None
    parts: list[OrderPartIn] | None = None
    amount_paid: float | None = None
    payment_status: str | None = None

    @field_validator("payment_status")
    @classmethod
    def _valid_payment_status(cls, v: str | None) -> str | None:
        return _validate_payment_status(v)


def _normalize_parts(parts: list[OrderPartIn]) -> list[dict]:
    out = []
    for p in parts:
        out.append({
            "id": p.id or uuid.uuid4().hex,
            "name": p.name,
            "qty": p.qty,
            "material": p.material,
            "est_minutes": p.est_minutes,
            **{f: getattr(p, f) for f in ASK_FIELDS},
        })
    return out


async def _derive(session: AsyncSession, order: Order) -> tuple[str, float, int, float | None]:
    result = await session.execute(
        select(Job.status, Job.filament_cost).where(Job.order_id == order.id)
    )
    rows = result.all()
    statuses = [r[0] for r in rows]
    active = [s for s in statuses if s != JobStatus.CANCELLED]
    completed = [s for s in active if s == JobStatus.COMPLETE]
    # Manual hold overrides derived state (per spec).
    if order.on_hold:
        status = "hold"
    elif not active:
        status = "queued"
    elif all(s == JobStatus.COMPLETE for s in active):
        status = "complete"
    else:
        status = "in_progress"
    progress = (len(completed) / len(active)) if active else 0.0
    cost_values = [cost for r in rows if (cost := r[1]) is not None]
    filament_cost_total = round(sum(cost_values), 2) if cost_values else None
    return status, round(progress, 4), len(active), filament_cost_total


async def _to_dict(session: AsyncSession, o: Order, with_jobs: bool = False) -> dict:
    status, progress, job_count, filament_cost_total = await _derive(session, o)
    data = {
        "id": o.id,
        "order_type": o.order_type,
        "customer": o.customer,
        "title": o.title,
        "due_date": o.due_date,
        "notes": o.notes,
        "on_hold": o.on_hold,
        "parts": o.parts or [],
        "amount_paid": o.amount_paid,
        "payment_status": o.payment_status,
        "filament_cost_total": filament_cost_total,
        "status": status,
        "progress": progress,
        "job_count": job_count,
        "created_at": o.created_at,
        "updated_at": o.updated_at,
    }
    if with_jobs:
        result = await session.execute(
            select(Job).where(Job.order_id == o.id, Job.status != JobStatus.CANCELLED)
            .order_by(Job.queue_position)
        )
        jobs = result.scalars().all()
        data["jobs"] = [
            {
                "id": j.id,
                "name": j.name,
                "status": j.status,
                "plate_number": j.plate_number,
                "uploaded_file_id": j.uploaded_file_id,
                "queue_position": j.queue_position,
            }
            for j in jobs
        ]
        await plate_counts.add_places(session, jobs, data["jobs"])
    return data


async def _get_or_404(order_id: OrderId, session: AsyncSession) -> Order:
    o = await session.get(Order, order_id)
    if o is None:
        raise HTTPException(404, f"Order {order_id} not found")
    return o


@router.get("", summary="List orders", response_model=list[OrderOut], response_model_exclude_unset=True,
            dependencies=[Depends(require_scope("orders:read"))])
async def list_orders(session: AsyncSession = Depends(get_session)) -> list[dict]:
    """All orders ordered by creation date descending. Each order includes derived
    status (queued / in_progress / complete / hold) and progress fraction."""
    result = await session.execute(select(Order).order_by(Order.created_at.desc()))
    return [await _to_dict(session, o) for o in result.scalars().all()]


@router.post("", status_code=201, summary="Create order", response_model=OrderOut, response_model_exclude_unset=True,
            responses={422: {"description": "Customer work is recorded as a project, not an order"}},
            dependencies=[Depends(require_scope("orders:write"))])
async def create_order(body: OrderCreate, session: AsyncSession = Depends(get_session)) -> dict:
    _no_new_customer_orders(body.order_type)
    now = datetime.now(timezone.utc).isoformat()
    order = Order(
        order_type=body.order_type,
        customer=body.customer,
        title=body.title,
        due_date=body.due_date,
        notes=body.notes,
        on_hold=False,
        parts=_normalize_parts(body.parts),
        amount_paid=body.amount_paid,
        payment_status=body.payment_status,
        created_at=now,
        updated_at=now,
    )
    session.add(order)
    await session.commit()
    await session.refresh(order)
    return await _to_dict(session, order, with_jobs=True)


@router.get(
    "/{order_id}",
    summary="Get order",
    response_model=OrderOut,
    response_model_exclude_unset=True,
    responses={
        404: {"description": "Order not found"},
    },
    dependencies=[Depends(require_scope("orders:read"))],
)
async def get_order(order_id: OrderId, session: AsyncSession = Depends(get_session)) -> dict:
    """Order detail including all non-cancelled jobs."""
    return await _to_dict(session, await _get_or_404(order_id, session), with_jobs=True)


@router.patch(
    "/{order_id}",
    summary="Update order",
    response_model=OrderOut,
    response_model_exclude_unset=True,
    responses={
        404: {"description": "Order not found"},
        422: {"description": "Customer work is recorded as a project, not an order"},
    },
    dependencies=[Depends(require_scope("orders:write"))],
)
async def patch_order(order_id: OrderId, body: OrderPatch,
                      session: AsyncSession = Depends(get_session)) -> dict:
    order = await _get_or_404(order_id, session)
    if body.order_type != order.order_type:   # editing a legacy customer order is fine; turning one into it is not
        _no_new_customer_orders(body.order_type)
    fields = body.model_dump(exclude_unset=True)
    if "parts" in fields and fields["parts"] is not None:
        order.parts = _normalize_parts([OrderPartIn(**p) for p in fields.pop("parts")])
    else:
        fields.pop("parts", None)
    for k, v in fields.items():
        setattr(order, k, v)
    order.updated_at = datetime.now(timezone.utc).isoformat()
    await session.commit()
    await session.refresh(order)
    return await _to_dict(session, order, with_jobs=True)


@router.delete(
    "/{order_id}",
    status_code=204,
    summary="Delete order",
    responses={
        404: {"description": "Order not found"},
    },
    dependencies=[Depends(require_scope("orders:write"))],
)
async def delete_order(order_id: OrderId, session: AsyncSession = Depends(get_session)) -> None:
    order = await _get_or_404(order_id, session)
    await session.execute(update(Job).where(Job.order_id == order_id).values(order_id=None))
    # A project (e.g. one converted from this order by v032) may point at it; projects.order_id has no ON DELETE.
    await session.execute(update(Project).where(Project.order_id == order_id).values(order_id=None))
    await session.delete(order)
    await session.commit()
