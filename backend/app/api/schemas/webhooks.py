"""Responses of `/api/v1/webhooks` (type-safety R9). The destination secret is write-only: only `has_secret` is returned."""
from __future__ import annotations

from .common import ApiModel


class WebhookDestinationOut(ApiModel):
    id: int
    name: str
    url: str | None
    has_secret: bool
    events: list[str]
    enabled: bool
    created_at: str
    updated_at: str
    last_attempt_at: str | None
    last_success_at: str | None
    last_status: int | None
    last_error: str | None


class WebhookTestOut(ApiModel):
    ok: bool
    status: int | None
    error: str | None
