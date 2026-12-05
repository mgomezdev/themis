"""Responses of `/api/v1/events` (events.py): the event catalog, per-subscriber counters and the durable outbox's deliveries."""
from __future__ import annotations

from typing import Literal

from .common import ApiModel, JsonObject


class EventClassOut(ApiModel):
    name: str
    version: int
    durability: Literal["best_effort", "durable"]
    description: str
    source: str | None


class EventSubscriberOut(ApiModel):
    subscriber: str
    event: str | None
    kind: str
    plugin_id: str | None
    delivered: int
    failed: int
    timed_out: int
    dropped: int
    skipped_inactive: int
    queue_depth: int
    last_error: str | None
    last_error_at: str | None
    last_ok_at: str | None
    last_event_id: str | None
    durable_pending: int
    durable_dead: int


class EventDeliveryOut(ApiModel):
    id: int
    event_id: str
    name: str
    dedup_key: str | None
    occurred_at: str
    entities: JsonObject
    correlation_id: str | None
    subscriber: str
    status: str
    attempts: int
    next_attempt_at: str
    last_attempt_at: str | None
    delivered_at: str | None
    last_error: str | None


class DeliveryRetryOut(ApiModel):
    id: int
    status: str
