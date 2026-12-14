"""Responses of `/api/v1/auth` (type-safety R9): login, session introspection and offline admin recovery."""
from __future__ import annotations

from .common import ApiModel
from ...ids import CustomerId


class SessionCustomerOut(ApiModel):
    id: CustomerId
    name: str
    email: str | None


class LoginOut(ApiModel):
    """The new session key. `admin` is present (true) only for an admin login, absent for a customer login: serve with
    `response_model_exclude_unset=True`."""
    key: str
    customer: SessionCustomerOut | None
    admin: bool | None = None


class SessionOut(ApiModel):
    """`role` is `admin` / `staff` / `customer`, or null when the request carries no valid credential. `key_name` is present only
    with `?include_identity=true` (serve with `response_model_exclude_unset=True`)."""
    local: bool
    role: str | None
    customer: SessionCustomerOut | None
    scopes: list[str]
    key_name: str | None = None


class DetailOut(ApiModel):
    detail: str
