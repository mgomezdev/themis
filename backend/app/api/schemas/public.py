"""Response of `/api/v1/public/projects/{token}` (public.py). UNAUTHENTICATED: anyone with the share token reads it, so the model is a
whitelist of exactly the keys the route builds today."""
from __future__ import annotations

from .common import ApiModel, Number


class PublicItemOut(ApiModel):
    name: str
    quantity: int
    quantity_completed: int


class PublicPartOut(ApiModel):
    name: str
    quantity: int


class PublicLinkOut(ApiModel):
    url: str
    label: str | None


class PublicProjectOut(ApiModel):
    name: str
    customer: str
    due_date: str | None
    on_hold: bool
    items: list[PublicItemOut]
    parts: list[PublicPartOut]
    links: list[PublicLinkOut]
    jobs_total: int
    jobs_complete: int
    estimate_seconds_remaining: Number | None
    updated_at: str
